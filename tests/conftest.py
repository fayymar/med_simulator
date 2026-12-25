import itertools
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from fakes import FakeGroq, FakeSupabase

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ORG_A = "00000000-0000-4000-8000-00000000000a"
ORG_B = "00000000-0000-4000-8000-00000000000b"
STUDENT_A = "11111111-1111-4111-8111-11111111111a"
STUDENT_B = "11111111-1111-4111-8111-11111111111b"
ADMIN_A = "22222222-2222-4222-8222-22222222222a"
PASSWORD = "test-pass-1"  # accounts exist only in the in-memory fake database

CASE_IDS = [c["id"] for c in json.loads((ROOT / "cases/index.json").read_text(encoding="utf-8"))]


def pytest_addoption(parser):
    parser.addoption("--golden-update", action="store_true",
                     help="Rewrite the committed digests of the AI patient requests (needs the owner's approval)")
    parser.addoption("--golden-dump", metavar="DIR",
                     help="Write the readable AI patient requests to DIR (must be outside the repository)")


class App:
    def __init__(self, url, groq, db):
        self.url, self.groq, self.db = url, groq, db


@pytest.fixture(scope="session")
def _running_app():
    """The real application, started as on Render, pointed at the local fakes."""
    groq, db = FakeGroq(), FakeSupabase()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # CHAT_MODEL / GROQ_MODEL are removed on purpose: the baseline is the code default.
    env = {k: v for k, v in os.environ.items() if k not in ("CHAT_MODEL", "GROQ_MODEL", "ALLOWED_ORIGINS")}
    env.update(GROQ_API_KEY="test-key", GROQ_URL=f"{groq.url}/openai/v1/chat/completions",
               SUPABASE_URL=db.url, SUPABASE_SERVICE_KEY="sb_secret_test", SUPABASE_SCHEMA="medsim_en",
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
        yield App(url, groq, db)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        groq.close()
        db.close()


@pytest.fixture
def app(_running_app):
    """The running application with fresh fakes: two organisations, one student in each, one instructor."""
    from api.main import hash_password
    _running_app.groq.reset()
    db = _running_app.db
    db.reset()
    pwd_hash, salt = hash_password(PASSWORD)
    account = {"password_hash": pwd_hash, "password_salt": salt, "is_active": True}
    db.tables["organizations"] = [{"id": ORG_A, "slug": "a"}, {"id": ORG_B, "slug": "b"}]
    db.tables["students"] = [
        {"id": STUDENT_A, "organization_id": ORG_A, "login": "STU-901", "must_change_password": False, **account},
        {"id": STUDENT_B, "organization_id": ORG_B, "login": "STU-902", "must_change_password": False, **account},
    ]
    db.tables["admins"] = [{"id": ADMIN_A, "organization_id": ORG_A, "login": "ADM-91", **account}]
    return _running_app


_addresses = itertools.count(1)


@pytest.fixture
def api(app):
    """HTTP client with its own address, so rate limits do not leak between tests."""
    n = next(_addresses)
    with httpx.Client(base_url=app.url, trust_env=False,
                      headers={"X-Forwarded-For": f"10.0.{n // 250}.{n % 250 + 1}"}) as client:
        yield client


@pytest.fixture
def admin_headers(api):
    token = api.post("/api/admin-login", json={"login": "ADM-91", "password": PASSWORD}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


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
    page.set_default_timeout(10_000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    context.close()
    assert not errors, f"JavaScript errors on the page: {errors}"
