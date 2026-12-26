"""What only a super admin can do: instructors, organisations, settings, the log of actions.

Super admins themselves are neither made nor changed here, so nobody can shut the last one out.
"""
import secrets
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import auth, config, db, settings
from .web import as_text, as_uuid, limiter, read_json

router = APIRouter(prefix="/api/admin/system")

LOG_PAGE = 50


async def require_super_admin(request: Request) -> dict:
    staff = await auth.require_staff(request)
    if staff["role"] != auth.SUPER_ADMIN:
        raise HTTPException(403, "Only a super admin can do this")
    return staff


# ── Instructors ──────────────────────────────────────
@router.get("/staff")
async def list_staff(request: Request):
    await require_super_admin(request)
    return await db.select_all("admins", "id,login,role,organization_id,is_active,must_change_password,created_at", order="login")


async def temporary_password() -> tuple:
    """(password, columns to store)"""
    password = auth.make_temp_password()
    pwd_hash, salt = await run_in_threadpool(auth.hash_password, password)
    return password, {"password_hash": pwd_hash, "password_salt": salt, "must_change_password": True}


@router.post("/staff")
@limiter.limit("20/minute")
async def create_instructor(request: Request, response: Response):
    """`{organization_id}`: the next free ID with a temporary password, which is in this answer and nowhere else."""
    boss = await require_super_admin(request)
    organization = await find_organization((await read_json(request)).get("organization_id"))
    used = [int(a["login"].split("-")[1]) for a in await db.select_all("admins", "login") if a["login"].startswith("ADM-")]
    login = f"ADM-{max(used, default=0) + 1:02d}"
    password, columns = await temporary_password()
    await auth.audit(boss, "instructor_created", organization["id"], instructor=login)
    await db.insert("admins", {"login": login, "organization_id": organization["id"], "role": "instructor", **columns})
    return {"login": login, "temp_password": password}


async def find_instructor(admin_id: str) -> dict:
    account = await db.select_one("admins", "id,login,role,organization_id,is_active", id=db.eq(as_uuid(admin_id, "instructor")))
    if not account:
        raise HTTPException(404, "Instructor not found")
    if account["role"] == auth.SUPER_ADMIN:
        raise HTTPException(409, "A super admin cannot be changed here")
    return account


async def close_sessions(admin_id: str):
    await db.update("sessions", {"revoked_at": auth.now().isoformat()}, admin_id=db.eq(admin_id), revoked_at="is.null")


@router.post("/staff/{admin_id}/reset-password")
@limiter.limit("20/minute")
async def reset_password(admin_id: str, request: Request, response: Response):
    boss = await require_super_admin(request)
    account = await find_instructor(admin_id)
    password, columns = await temporary_password()
    await auth.audit(boss, "instructor_password_reset", account["organization_id"], instructor=account["login"])
    await db.update("admins", columns, id=db.eq(account["id"]), role="eq.instructor")
    await close_sessions(account["id"])
    return {"login": account["login"], "temp_password": password}


@router.post("/staff/{admin_id}/active")
async def set_active(admin_id: str, request: Request):
    """`{active}`: an account that is off cannot sign in. What the person has done stays."""
    boss = await require_super_admin(request)
    active = (await read_json(request)).get("active")
    if not isinstance(active, bool):
        raise HTTPException(400, "Invalid request")
    account = await find_instructor(admin_id)
    if bool(account["is_active"]) != active:
        await auth.audit(boss, "instructor_switched_on" if active else "instructor_switched_off", account["organization_id"],
                         instructor=account["login"])
        await db.update("admins", {"is_active": active}, id=db.eq(account["id"]), role="eq.instructor")
    if not active:
        await close_sessions(account["id"])
    return {"ok": True}


# ── Organisations ────────────────────────────────────
@router.get("/organizations")
async def list_organizations(request: Request):
    await require_super_admin(request)
    students = await db.select_all("students", "organization_id", is_active="eq.true")
    return [{**o, "students": sum(s["organization_id"] == o["id"] for s in students)}
            for o in await db.select_all("organizations", "id,name", order="name,id")]


async def find_organization(organization_id) -> dict:
    row = await db.select_one("organizations", "id,name", id=db.eq(as_uuid(organization_id, "organisation")))
    if not row:
        raise HTTPException(404, "Organisation not found")
    return row


async def organization_name(raw, but: str = None) -> str:
    """A name that no other organisation has."""
    name = " ".join(as_text(raw, "name", 200).split())
    if not 2 <= len(name) <= 80:
        raise HTTPException(400, "The name of an organisation has from 2 to 80 characters")
    if any(o["name"].casefold() == name.casefold() and o["id"] != but for o in await db.select_all("organizations", "id,name")):
        raise HTTPException(409, "There is already an organisation with this name")
    return name


@router.post("/organizations")
async def create_organization(request: Request):
    boss = await require_super_admin(request)
    name = await organization_name((await read_json(request)).get("name"))
    await auth.audit(boss, "organization_created", organization=name)
    [row] = await db.insert("organizations", {"name": name, "slug": f"org-{secrets.token_hex(6)}"})
    return {"id": row["id"]}


@router.put("/organizations/{organization_id}")
async def rename_organization(organization_id: str, request: Request):
    boss = await require_super_admin(request)
    data = await read_json(request)
    row = await find_organization(organization_id)
    name = await organization_name(data.get("name"), but=row["id"])
    await auth.audit(boss, "organization_renamed", row["id"], before=row["name"], after=name)
    await db.update("organizations", {"name": name}, id=db.eq(row["id"]))
    return {"ok": True}


# ── Settings ─────────────────────────────────────────
@router.get("/settings")
async def read_settings(request: Request):
    """`ai` is only shown: it is chosen on the server, together with the keys."""
    await require_super_admin(request)
    values = await settings.current()
    return {"settings": [{"name": name, "value": values[name], "default": default, "min": low, "max": high}
                         for name, (default, low, high) in settings.LIMITS.items()],
            "ai": {"patient": config.PATIENT_AI, "review": config.EVALUATOR_AI}}


@router.put("/settings")
async def change_settings(request: Request):
    """`{settings: {name: number}}`, all of them. They apply to later sign-ins and tokens."""
    boss = await require_super_admin(request)
    wanted = (await read_json(request)).get("settings")
    if not isinstance(wanted, dict) or set(wanted) != set(settings.LIMITS):
        raise HTTPException(400, "Invalid settings")
    for name, (_, low, high) in settings.LIMITS.items():
        if type(wanted[name]) is not int or not low <= wanted[name] <= high:
            raise HTTPException(400, f"{name.replace('_', ' ').capitalize()}: a whole number from {low} to {high}")
    before = await settings.current()
    changed = {name: {"before": before[name], "after": wanted[name]} for name in wanted if before[name] != wanted[name]}
    if changed:
        await auth.audit(boss, "settings_changed", **changed)
        await db.insert("system_settings", {"admin_id": boss["id"], "settings": wanted})
    return {"ok": True}


# ── Log of actions ───────────────────────────────────
def moment(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if not parsed or not parsed.tzinfo:
        raise HTTPException(400, "Invalid date")
    return parsed.isoformat()


@router.get("/log")
async def read_log(request: Request):
    """The latest entries first. Filters: `admin`, `organization`, `from`, `to` (not included), `before` (an entry's id)."""
    await require_super_admin(request)
    asked, filters = request.query_params, {}
    if asked.get("admin"):
        filters["admin_id"] = db.eq(as_uuid(asked["admin"], "person"))
    if asked.get("organization"):
        filters["organization_id"] = db.eq(as_uuid(asked["organization"], "organisation"))
    period = [f"{op}.{moment(asked[name])}" for name, op in (("from", "gte"), ("to", "lt")) if asked.get(name)]
    if period:
        filters["created_at"] = period
    if asked.get("before"):
        if not asked["before"].isascii() or not asked["before"].isdigit() or len(asked["before"]) > 18:
            raise HTTPException(400, "Invalid entry")
        filters["id"] = f"lt.{asked['before']}"
    rows = await db.select("audit_log", "id,created_at,admin_id,organization_id,action,details",
                           order="id.desc", limit=str(LOG_PAGE + 1), **filters)
    return {"entries": rows[:LOG_PAGE], "more": len(rows) > LOG_PAGE}
