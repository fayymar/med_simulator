"""Sign-in, sessions and roles.

A session is a random secret in an HttpOnly cookie; the database keeps its SHA-256
digest. Every request finds its user here: identifiers sent by the browser never
decide who is asking.
"""
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import config, db, settings
from .web import Throttle

STUDENT_COOKIE = "medsim_student"
STAFF_COOKIE = "medsim_staff"
SUPER_ADMIN = "super_admin"

# Issued IDs: STU-001, ADM-01, ... (letters, digits and a dash)
LOGIN_REGEX = re.compile(r"^[A-Z]{2,5}-\d{1,5}$")
# No look-alike characters (0/O, 1/l/I) so a password or token is easy to read out.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
TOKEN_REGEX = re.compile(rf"^[{ALPHABET}]{{20}}$")

# Guessing one account's password is slowed down whatever address it comes from.
password_throttle = Throttle(limit=20, seconds=300)


def now() -> datetime:
    return datetime.now(timezone.utc)


def is_past(timestamp) -> bool:
    return not timestamp or datetime.fromisoformat(timestamp.replace("Z", "+00:00")) <= now()


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def normalize_login(raw) -> str:
    return re.sub(r"\s+", "", str(raw or "")).upper()


# ── Passwords and tokens ─────────────────────────────
def hash_password(password: str, salt: str = None) -> tuple:
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return pwd_hash, salt


def password_matches(password: str, record: dict) -> bool:
    if not record.get("password_hash") or not record.get("password_salt"):
        return False
    check, _ = hash_password(password, record["password_salt"])
    return hmac.compare_digest(check, record["password_hash"])


async def find_by_password(table: str, login, password):
    """The active account with this ID and password, or 401."""
    login = normalize_login(login)
    if not LOGIN_REGEX.match(login):
        raise HTTPException(401, "Wrong ID or password")
    password_throttle.check(f"{table}:{login}")
    account = await db.select_one(table, login=db.eq(login), is_active="eq.true")
    if not account or not isinstance(password, str) \
            or not await run_in_threadpool(password_matches, password, account):
        raise HTTPException(401, "Wrong ID or password")
    return account


def make_temp_password() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def make_student_token() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(20))
    return "-".join(raw[i:i + 5] for i in range(0, 20, 5))


def normalize_token(raw) -> str:
    return re.sub(r"[\s-]+", "", str(raw or "")).lower()


# ── Sessions ─────────────────────────────────────────
async def open_session(response: Response, *, student_id: str = None, admin_id: str = None, not_after: str = None):
    setting, cookie = (("student_session_hours", STUDENT_COOKIE) if student_id
                       else ("staff_session_hours", STAFF_COOKIE))
    expires = now() + timedelta(hours=await settings.value(setting))
    if not_after:
        expires = min(expires, datetime.fromisoformat(not_after.replace("Z", "+00:00")))
    secret = secrets.token_urlsafe(32)
    await db.insert("sessions", {"token_hash": digest(secret), "student_id": student_id, "admin_id": admin_id,
                                 "expires_at": expires.isoformat()})
    response.set_cookie(cookie, secret, max_age=int((expires - now()).total_seconds()), path="/",
                        httponly=True, secure=config.COOKIE_SECURE, samesite="strict")


async def close_session(request: Request, response: Response, cookie: str):
    if secret := request.cookies.get(cookie):
        await db.update("sessions", {"revoked_at": now().isoformat()},
                        token_hash=db.eq(digest(secret)), revoked_at="is.null")
    response.delete_cookie(cookie, path="/", httponly=True, secure=config.COOKIE_SECURE, samesite="strict")


async def close_all_sessions(student_ids: list):
    await db.update("sessions", {"revoked_at": now().isoformat()},
                    student_id=db.is_in(student_ids), revoked_at="is.null")


async def _session_owner(request: Request, cookie: str, table: str, column: str, columns: str):
    secret = request.cookies.get(cookie)
    if not secret:
        return None
    session = await db.select_one("sessions", f"{column},expires_at", token_hash=db.eq(digest(secret)),
                                  revoked_at="is.null")
    if not session or not session[column] or is_past(session["expires_at"]):
        return None
    return await db.select_one(table, columns, id=db.eq(session[column]), is_active="eq.true")


async def require_student(request: Request) -> dict:
    student = await _session_owner(request, STUDENT_COOKIE, "students", "student_id", "id,login,organization_id")
    if not student:
        raise HTTPException(401, "Please sign in")
    return student


async def require_staff(request: Request) -> dict:
    admin = await _session_owner(request, STAFF_COOKIE, "admins", "admin_id", "id,login,organization_id,role")
    if not admin:
        raise HTTPException(401, "Instructor sign-in required")
    return admin


def may_access(staff: dict, organization_id) -> bool:
    """An instructor works inside one organisation, a super admin in all of them."""
    if staff["role"] == SUPER_ADMIN:
        return True
    return bool(organization_id) and organization_id == staff["organization_id"]


async def audit(staff: dict, action: str, organization_id=None, **details):
    """Written before the action: an action that cannot be recorded does not happen."""
    await db.insert("audit_log", {"admin_id": staff["id"], "organization_id": organization_id,
                                  "action": action, "details": details})
