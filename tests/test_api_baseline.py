"""Service, pages and sign-in with a password, checked over HTTP against local fakes."""
import re

import pytest

from conftest import PASSWORD, STUDENT_A
from test_attempts import finish, start


# ── Service and pages ────────────────────────────────
def test_health_and_db_ping(api):
    assert api.get("/health").json() == {"status": "ok"}
    assert api.head("/health").status_code == 200
    assert api.get("/api/db-ping").json() == {"ok": True}


@pytest.mark.parametrize("path", ["/", "/index.html", "/exam.html", "/admin.html"])
def test_pages_are_served_with_security_headers(api, path):
    r = api.get(path)
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert api.head(path).status_code == 200


# ── Student sign-in ──────────────────────────────────
@pytest.mark.parametrize("login", ["STU-901", "stu-901", " Stu - 901 "])
def test_login(api, login):
    r = api.post("/api/login", json={"login": login, "password": PASSWORD})
    assert r.status_code == 200
    assert r.json() == {"login": "STU-901", "must_change_password": False}
    assert api.get("/api/me").json() == {"login": "STU-901"}


@pytest.mark.parametrize("login, password, status", [
    ("STU-901", "wrong", 401), ("STU-999", PASSWORD, 401), ("ADM-91", PASSWORD, 401), ("STU-901", "", 401),
    ("nonsense", PASSWORD, 401), ("STU-901&is_active=eq.false", PASSWORD, 401), ("STU-901", ["x"], 401)])
def test_login_refused(api, login, password, status):
    assert api.post("/api/login", json={"login": login, "password": password}).status_code == status


def test_disabled_student_cannot_sign_in(app, api):
    app.db.tables["students"][0]["is_active"] = False
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401


def test_change_password(api, student):
    def change(old, new):
        return api.post("/api/change-password", json={"login": "STU-901", "old_password": old, "new_password": new}).status_code
    assert change(PASSWORD, "short") == 400
    assert change(PASSWORD, PASSWORD) == 400
    assert change("wrong", "new-pass-1") == 401
    assert change(PASSWORD, "new-pass-1") == 200
    assert api.get("/api/me").status_code == 200
    assert student.get("/api/me").status_code == 401  # sessions opened with the old password
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401
    assert api.post("/api/login", json={"login": "STU-901", "password": "new-pass-1"}).status_code == 200


def test_temporary_password_does_not_open_a_session(app, api):
    app.db.tables["students"][0]["must_change_password"] = True
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).json()["must_change_password"] is True
    assert api.get("/api/me").status_code == 401


def test_logout_ends_the_session_on_the_server(connect, api):
    api.post("/api/login", json={"login": "STU-901", "password": PASSWORD})
    copy = connect()
    copy.cookies.update(api.cookies)
    assert copy.get("/api/me").status_code == 200
    assert api.post("/api/logout").json() == {"ok": True}
    assert copy.get("/api/me").status_code == 401


def test_guessing_one_password_is_slowed_down_from_any_address(connect):
    codes = [connect().post("/api/login", json={"login": "STU-998", "password": "x"}).status_code for _ in range(21)]
    assert codes == [401] * 20 + [429]


# ── Instructors ──────────────────────────────────────
def test_admin_login(app, api, connect):
    r = api.post("/api/admin/login", json={"login": "adm-91", "password": PASSWORD})
    assert r.json() == api.get("/api/admin/me").json() == {
        "login": "ADM-91", "role": "instructor", "organization_id": app.db.tables["admins"][0]["organization_id"]}
    assert api.get("/api/me").status_code == 401
    # A second sign-in with the same ID does not end the first one; signing out ends only its own.
    second = connect()
    second.post("/api/admin/login", json={"login": "ADM-91", "password": PASSWORD})
    second.post("/api/admin/logout")
    assert (api.get("/api/admin/me").status_code, second.get("/api/admin/me").status_code) == (200, 401)
    assert api.post("/api/admin/login", json={"login": "ADM-91", "password": "wrong"}).status_code == 401
    assert api.post("/api/admin/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401


def test_admin_login_is_rate_limited(api):
    codes = [api.post("/api/admin/login", json={"login": "x"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


def test_student_list(app, student, staff):
    finish(student, start(app, student))
    start(app, student)  # not finished: not counted
    assert staff.get("/api/admin/students").json() == [
        {"id": STUDENT_A, "login": "STU-901", "must_change_password": False, "cases_completed": 1, "reviews_failed": 0, "token": None, "groups": []}]


def test_reset_student_password(api, student, staff):
    path = f"/api/admin/students/{STUDENT_A}/reset-password"
    temporary = staff.post(path).json()["temp_password"]
    assert re.fullmatch(r"[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}", temporary)
    assert student.get("/api/me").status_code == 401
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401
    assert api.post("/api/login", json={"login": "STU-901", "password": temporary}).json()["must_change_password"] is True
    staff.post("/api/admin/student-tokens", json={"student_ids": [STUDENT_A]})
    assert staff.post(path).status_code == 409


def test_only_the_english_schema_is_used(app, student, staff):
    finish(student, start(app, student))
    student.post("/api/feedback", json={"message": "x"})
    staff.get("/api/admin/feedback")
    assert app.db.schemas_used == {"medsim_en"}
