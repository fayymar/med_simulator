"""What only a super admin can do, and how the staff change their own passwords."""
import pytest

from api import config
from conftest import ADMIN_A, ADMIN_B, ORG_A, ORG_B, PASSWORD, STUDENT_A, SUPER_ADMIN

SYSTEM = "/api/admin/system"
NEW = "a-longer-password"
SETTINGS = {"student_token_days": 30, "student_session_hours": 5, "staff_session_hours": 3}


@pytest.fixture
def boss(sign_in):
    return sign_in(admin_id=SUPER_ADMIN)


def enter(client, login, password):
    return client.post("/api/admin/login", json={"login": login, "password": password})


def change(client, login, old, new=NEW):
    return client.post("/api/admin/change-password", json={"login": login, "old_password": old, "new_password": new})


def actions(app):
    return [(a["admin_id"], a["organization_id"], a["action"], a["details"]) for a in app.db.tables["audit_log"]]


def account(app, login):
    return next(a for a in app.db.tables["admins"] if a["login"] == login)


# ── Who may ──────────────────────────────────────────
@pytest.mark.parametrize("method, path, body", [
    ("GET", "/staff", None), ("POST", "/staff", {"organization_id": ORG_A}), ("POST", f"/staff/{ADMIN_B}/reset-password", {}),
    ("POST", f"/staff/{ADMIN_B}/active", {"active": False}), ("GET", "/organizations", None),
    ("POST", "/organizations", {"name": "Mine"}), ("PUT", f"/organizations/{ORG_B}", {"name": "Mine"}),
    ("GET", "/settings", None), ("PUT", "/settings", {"settings": SETTINGS}), ("GET", "/log", None)])
def test_an_instructor_may_do_none_of_it(app, staff, method, path, body):
    before = repr({t: rows for t, rows in app.db.tables.items() if t != "case_assets"})
    assert staff.request(method, SYSTEM + path, json=body).status_code == 403
    assert repr({t: rows for t, rows in app.db.tables.items() if t != "case_assets"}) == before


# ── Instructors ──────────────────────────────────────
def test_a_new_instructor_must_choose_a_password(app, boss, connect):
    made = boss.post(f"{SYSTEM}/staff", json={"organization_id": ORG_B}).json()
    assert made["login"] == "ADM-93"
    assert actions(app) == [(SUPER_ADMIN, ORG_B, "instructor_created", {"instructor": "ADM-93"})]
    assert made["temp_password"] not in repr([app.db.tables["admins"], app.db.tables["audit_log"]])

    person = connect()
    r = enter(person, "ADM-93", made["temp_password"])
    assert r.json() == {"login": "ADM-93", "must_change_password": True} and "set-cookie" not in r.headers
    assert change(person, "ADM-93", made["temp_password"]).json() == {"login": "ADM-93", "role": "instructor", "organization_id": ORG_B}
    assert [s["login"] for s in person.get("/api/admin/students").json()] == ["STU-902"]
    assert enter(connect(), "ADM-93", made["temp_password"]).status_code == 401
    assert enter(connect(), "ADM-93", NEW).json()["role"] == "instructor"


def test_the_list_has_no_password_data(boss):
    rows = boss.get(f"{SYSTEM}/staff").json()
    assert [r["login"] for r in rows] == ["ADM-90", "ADM-91", "ADM-92"]
    assert set(rows[0]) == {"id", "login", "role", "organization_id", "is_active", "must_change_password", "created_at"}


def test_reset_ends_the_password_and_sessions(app, boss, staff, connect):
    given = boss.post(f"{SYSTEM}/staff/{ADMIN_A}/reset-password").json()
    assert given["login"] == "ADM-91"
    assert staff.get("/api/admin/me").status_code == 401
    assert enter(connect(), "ADM-91", PASSWORD).status_code == 401
    assert enter(connect(), "ADM-91", given["temp_password"]).json()["must_change_password"] is True
    assert actions(app) == [(SUPER_ADMIN, ORG_A, "instructor_password_reset", {"instructor": "ADM-91"})]


def test_switching_off_and_on(app, boss, staff, connect):
    def switch(active):
        return boss.post(f"{SYSTEM}/staff/{ADMIN_A}/active", json={"active": active}).status_code
    assert switch("no") == 400
    assert switch(False) == switch(False) == 200
    assert staff.get("/api/admin/me").status_code == 401
    assert enter(connect(), "ADM-91", PASSWORD).status_code == change(connect(), "ADM-91", PASSWORD).status_code == 401
    assert switch(True) == 200
    assert staff.get("/api/admin/me").status_code == 401  # the old session does not come back
    assert enter(connect(), "ADM-91", PASSWORD).status_code == 200
    assert [a[2] for a in actions(app)] == ["instructor_switched_off", "instructor_switched_on"]


def test_no_super_admin_can_be_shut_out(app, boss):
    app.db.tables["admins"].append({**account(app, "ADM-90"), "id": STUDENT_A, "login": "ADM-94"})
    for target in (SUPER_ADMIN, STUDENT_A):
        assert boss.post(f"{SYSTEM}/staff/{target}/active", json={"active": False}).status_code == 409
        assert boss.post(f"{SYSTEM}/staff/{target}/reset-password").status_code == 409
    assert boss.get("/api/admin/me").status_code == 200 and actions(app) == []


def test_unknown_targets(app, boss):
    for organization, status in ((None, 400), ("x", 400), (STUDENT_A, 404)):
        assert boss.post(f"{SYSTEM}/staff", json={"organization_id": organization}).status_code == status
    assert boss.post(f"{SYSTEM}/staff/{STUDENT_A}/reset-password").status_code == 404
    assert len(app.db.tables["admins"]) == 3 and actions(app) == []


def test_what_cannot_be_recorded_does_not_happen(app, boss):
    app.db.fail_inserts_into = {"audit_log"}
    before = repr([app.db.tables[t] for t in ("admins", "organizations", "system_settings")])
    for method, path, body in [("POST", "/staff", {"organization_id": ORG_A}), ("POST", f"/staff/{ADMIN_A}/reset-password", {}),
                               ("POST", f"/staff/{ADMIN_A}/active", {"active": False}), ("POST", "/organizations", {"name": "New"}),
                               ("PUT", f"/organizations/{ORG_A}", {"name": "New"}), ("PUT", "/settings", {"settings": SETTINGS})]:
        assert boss.request(method, SYSTEM + path, json=body).status_code == 503, path
    assert repr([app.db.tables[t] for t in ("admins", "organizations", "system_settings")]) == before


# ── Own password ─────────────────────────────────────
def test_every_staff_member_can_change_the_own_password(app, staff, boss, connect):
    here = connect()
    assert change(here, "adm-91", PASSWORD).status_code == 200
    assert here.get("/api/admin/me").status_code == 200
    assert staff.get("/api/admin/me").status_code == 401  # signed in elsewhere before
    assert enter(connect(), "ADM-91", PASSWORD).status_code == 401 and enter(connect(), "ADM-91", NEW).status_code == 200
    assert change(connect(), "ADM-90", PASSWORD).json()["role"] == "super_admin"
    assert actions(app) == [(ADMIN_A, ORG_A, "own_password_changed", {}), (SUPER_ADMIN, ORG_A, "own_password_changed", {})]


@pytest.mark.parametrize("old, new, status", [
    ("wrong", NEW, 401), (None, NEW, 401), (PASSWORD, "short", 400), (PASSWORD, PASSWORD, 400), (PASSWORD, 12345678901, 400), (PASSWORD, None, 400)])
def test_refused_changes_of_a_password(app, api, staff, old, new, status):
    before = dict(account(app, "ADM-91"))
    assert change(api, "ADM-91", old, new).status_code == status
    assert account(app, "ADM-91") == before and staff.get("/api/admin/me").status_code == 200 and actions(app) == []


def test_a_session_cannot_change_somebody_elses_password(app, staff):
    assert change(staff, "ADM-92", "wrong").status_code == 401
    assert enter(staff, "ADM-92", PASSWORD).status_code == 200


# ── Organisations ────────────────────────────────────
def test_organisations(app, boss):
    made = boss.post(f"{SYSTEM}/organizations", json={"name": "  Medical   School "}).json()
    listed = boss.get(f"{SYSTEM}/organizations").json()
    assert listed == [{"id": made["id"], "name": "Medical School", "students": 0}, {"id": ORG_A, "name": "University A", "students": 1},
                      {"id": ORG_B, "name": "University B", "students": 1}]
    for name, status in (("medical school", 409), ("", 400), ("x", 400), ("x" * 81, 400), (5, 400)):
        assert boss.post(f"{SYSTEM}/organizations", json={"name": name}).status_code == status, name
        assert boss.put(f"{SYSTEM}/organizations/{ORG_A}", json={"name": name}).status_code == status, name
    assert boss.put(f"{SYSTEM}/organizations/{ORG_A}", json={"name": "UNIVERSITY A"}).status_code == 200
    assert boss.put(f"{SYSTEM}/organizations/{STUDENT_A}", json={"name": "Other"}).status_code == 404
    assert actions(app) == [(SUPER_ADMIN, None, "organization_created", {"organization": "Medical School"}),
                            (SUPER_ADMIN, ORG_A, "organization_renamed", {"before": "University A", "after": "UNIVERSITY A"})]


def test_a_new_organisation_is_separate(app, boss, connect):
    organization = boss.post(f"{SYSTEM}/organizations", json={"name": "Medical School"}).json()["id"]
    made, person = boss.post(f"{SYSTEM}/staff", json={"organization_id": organization}).json(), connect()
    change(person, made["login"], made["temp_password"])
    assert person.get("/api/admin/students").json() == []
    assert person.post("/api/admin/students/create", json={"count": 1}).json() == {"students": ["STU-903"]}
    assert [s["login"] for s in person.get("/api/admin/students").json()] == ["STU-903"]


# ── Settings ─────────────────────────────────────────
def test_settings_apply_to_later_tokens_and_sign_ins(app, boss, staff, connect):
    from datetime import datetime, timezone

    def left(timestamp):
        return round((datetime.fromisoformat(timestamp) - datetime.now(timezone.utc)).total_seconds() / 3600)
    first = boss.get(f"{SYSTEM}/settings").json()
    assert {s["name"]: s["value"] for s in first["settings"]} == {
        "student_token_days": config.STUDENT_TOKEN_DAYS, "student_session_hours": 12, "staff_session_hours": 12}
    assert boss.put(f"{SYSTEM}/settings", json={"settings": SETTINGS}).status_code == 200
    assert {s["name"]: s["value"] for s in boss.get(f"{SYSTEM}/settings").json()["settings"]} == SETTINGS

    enter(connect(), "ADM-91", PASSWORD)
    assert left(app.db.tables["sessions"][-1]["expires_at"]) == 3
    issued = staff.post("/api/admin/student-tokens", json={"student_ids": [STUDENT_A]}).json()
    assert left(issued["expires_at"]) == 30 * 24
    connect().post("/api/login", json={"token": issued["tokens"][0]["token"]})
    assert left(app.db.tables["sessions"][-1]["expires_at"]) == 5

    boss.put(f"{SYSTEM}/settings", json={"settings": SETTINGS})  # nothing changes, nothing is recorded
    changed = [a for a in actions(app) if a[2] == "settings_changed"]
    assert len(changed) == 1 and changed[0][3]["staff_session_hours"] == {"before": 12, "after": 3}


@pytest.mark.parametrize("wrong", [None, {}, {**SETTINGS, "x": 1}, {**SETTINGS, "student_token_days": 0}, {**SETTINGS, "student_token_days": 401},
                                   {**SETTINGS, "staff_session_hours": True}, {**SETTINGS, "staff_session_hours": 2.5}, {**SETTINGS, "staff_session_hours": "3"}])
def test_wrong_settings(app, boss, wrong):
    assert boss.put(f"{SYSTEM}/settings", json={"settings": wrong}).status_code == 400
    assert app.db.tables["system_settings"] == [] and actions(app) == []


# ── Log ──────────────────────────────────────────────
def test_the_log_page_by_page_and_its_filters(app, boss):
    app.db.tables["audit_log"] += [
        {"id": n, "created_at": f"2027-02-{1 + n // 10:02d}T10:00:00+00:00", "admin_id": ADMIN_A if n % 2 else ADMIN_B,
         "organization_id": ORG_A if n % 2 else ORG_B, "action": "x", "details": {}} for n in range(1, 121)]

    def read(**asked):
        answer = boss.get(f"{SYSTEM}/log", params=asked).json()
        return [e["id"] for e in answer["entries"]], answer["more"]
    assert read() == (list(range(120, 70, -1)), True)
    assert read(before=71) == (list(range(70, 20, -1)), True)
    assert read(before=21) == (list(range(20, 0, -1)), False)
    assert read(admin=ADMIN_A, before=6) == ([5, 3, 1], False)
    assert read(organization=ORG_B, before=6) == ([4, 2], False)
    assert read(**{"from": "2027-02-02T00:00:00Z", "to": "2027-02-03T00:00:00Z"}) == (list(range(19, 9, -1)), False)
    for asked in ({"before": "x"}, {"before": "²"}, {"admin": "x"}, {"organization": "x"}, {"from": "yesterday"}, {"to": "2027-02-01"}):
        assert boss.get(f"{SYSTEM}/log", params=asked).status_code == 400, asked


def test_sign_in_works_while_settings_cannot_be_read(app, connect):
    """Before migration 009, or if the table is out of reach."""
    del app.db.tables["system_settings"]
    assert enter(connect(), "ADM-91", PASSWORD).status_code == 200
