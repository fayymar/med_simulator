import itertools
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from fakes import FakeGroq, FakeSupabase

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.auth import STAFF_COOKIE, STUDENT_COOKIE, digest, hash_password  # noqa: E402

ORG_A = "00000000-0000-4000-8000-00000000000a"
ORG_B = "00000000-0000-4000-8000-00000000000b"
STUDENT_A = "11111111-1111-4111-8111-11111111111a"
STUDENT_B = "11111111-1111-4111-8111-11111111111b"
ADMIN_A = "22222222-2222-4222-8222-22222222222a"
ADMIN_B = "22222222-2222-4222-8222-22222222222b"
SUPER_ADMIN = "22222222-2222-4222-8222-222222222220"
PASSWORD = "test-pass-1"  # accounts exist only in the in-memory fake database

CASE_IDS = [c["id"] for c in json.loads((ROOT / "cases/index.json").read_text(encoding="utf-8"))]


def pytest_addoption(parser):
    parser.addoption("--golden-update", action="store_true",
                     help="Rewrite the committed digests of the AI patient requests (needs the owner's approval)")
    parser.addoption("--golden-dump", metavar="DIR",
                     help="Write the readable AI patient requests to DIR (must be outside the repository)")


class App:
    def __init__(self, url, groq, db, case_tables):
        self.url, self.groq, self.db, self.case_tables = url, groq, db, case_tables

    def case_id(self, slug):
        """The neutral ID a student sees for the case file `slug`."""
        return next(c["id"] for c in self.db.tables["cases"] if c["slug"] == slug)


@pytest.fixture(scope="session")
def _running_app():
    """The real application, started as on Render, pointed at the local fakes."""
    groq, db = FakeGroq(), FakeSupabase()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # CHAT_MODEL / GROQ_MODEL are removed on purpose: the baseline is the code default.
    env = {k: v for k, v in os.environ.items() if k not in ("CHAT_MODEL", "GROQ_MODEL", "AI_PROVIDER", "PATIENT_AI", "EVALUATOR_AI")}
    env.update(GROQ_API_KEY="test-key", GROQ_URL=f"{groq.url}/openai/v1/chat/completions",
               SUPABASE_URL=db.url, SUPABASE_SERVICE_KEY="sb_secret_test", SUPABASE_SCHEMA="medsim_en", COOKIE_SECURE="0", STARTS_PER_HOUR="1000", EXPIRY_CHECK_SECONDS="1",
               GRADING_CHECK_SECONDS="0.2", GRADING_WAIT_SECONDS="8", GRADING_RETRY_SECONDS="0.1,0.1",
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"], cwd=ROOT, env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("The application did not start")
            try:
                httpx.get(f"{url}/health", trust_env=False)
                break
            except httpx.TransportError:
                time.sleep(0.1)
        else:
            raise RuntimeError("The application did not answer /health in 10 seconds")
        # The cases are loaded by the real import tool; the database tables are then copied for each test.
        subprocess.run([sys.executable, "-m", "api.tools.import_cases"], cwd=ROOT, env=env, check=True,
                       stdout=subprocess.DEVNULL)
        yield App(url, groq, db, {t: db.tables[t] for t in ("cases", "case_versions", "case_assets")})
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        groq.close()
        db.close()


PASSWORD_HASH = dict(zip(("password_hash", "password_salt"), hash_password(PASSWORD)))


@pytest.fixture
def app(_running_app):
    """The running application with fresh fakes: two organisations with a student and an
    instructor in each, a super admin, and the five cases."""
    _running_app.groq.reset()
    db = _running_app.db
    db.reset()
    db.tables.update({t: [dict(r) for r in rows] for t, rows in _running_app.case_tables.items()})
    account = {**PASSWORD_HASH, "is_active": True}
    db.tables["organizations"] = [{"id": ORG_A, "slug": "a", "name": "University A"}, {"id": ORG_B, "slug": "b", "name": "University B"}]
    db.tables["students"] = [
        {"id": STUDENT_A, "organization_id": ORG_A, "login": "STU-901", "must_change_password": False, **account},
        {"id": STUDENT_B, "organization_id": ORG_B, "login": "STU-902", "must_change_password": False, **account},
    ]
    db.tables["admins"] = [
        {"id": ADMIN_A, "organization_id": ORG_A, "login": "ADM-91", "role": "instructor", **account},
        {"id": ADMIN_B, "organization_id": ORG_B, "login": "ADM-92", "role": "instructor", **account},
        {"id": SUPER_ADMIN, "organization_id": ORG_A, "login": "ADM-90", "role": "super_admin", **account},
    ]
    return _running_app


_addresses = itertools.count(1)


@pytest.fixture
def connect(app):
    """Makes HTTP clients, each with its own cookies and address, so rate limits do not leak between tests."""
    clients = []

    def connect():
        n = next(_addresses)
        clients.append(httpx.Client(base_url=app.url, trust_env=False,
                                    headers={"X-Forwarded-For": f"10.0.{n // 250}.{n % 250 + 1}"}))
        return clients[-1]
    yield connect
    for client in clients:
        client.close()


@pytest.fixture
def api(connect):
    """A visitor who has not signed in."""
    return connect()


def add_session(app, **owner):
    """A session as sign-in creates it, without the slow password check. Returns the cookie value."""
    secret = f"session-of-{next(iter(owner.values()))}"
    app.db.tables["sessions"].append({
        "id": secret, "token_hash": digest(secret), "student_id": None, "admin_id": None, "revoked_at": None,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), **owner})
    return secret


@pytest.fixture
def sign_in(app, connect):
    """sign_in(student_id=...) or sign_in(admin_id=...) gives a signed-in client."""
    def sign_in(**owner):
        client = connect()
        client.cookies.set(STUDENT_COOKIE if "student_id" in owner else STAFF_COOKIE, add_session(app, **owner))
        return client
    return sign_in


@pytest.fixture
def student(sign_in):
    return sign_in(student_id=STUDENT_A)


@pytest.fixture
def other_student(sign_in):
    return sign_in(student_id=STUDENT_B)


@pytest.fixture
def staff(sign_in):
    """An instructor of organisation A."""
    return sign_in(admin_id=ADMIN_A)


@pytest.fixture(scope="session")
def _browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        # CHROMIUM_PATH: use an already installed browser instead of `playwright install chromium`.
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        yield browser
        browser.close()


@pytest.fixture
def page(app, _browser):
    """A browser page that may only reach the application; page errors fail the test."""
    context = _browser.new_context(base_url=app.url, viewport={"width": 1440, "height": 900})
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(app.url) else route.abort())
    page = context.new_page()
    page.app = app
    page.set_default_timeout(10_000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    context.close()
    assert not errors, f"JavaScript errors on the page: {errors}"
