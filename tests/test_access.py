"""Who can see and do what. Every address is tried without sign-in, as somebody else and from another organisation."""
import re

import pytest

from api.auth import STAFF_COOKIE, STUDENT_COOKIE, digest
from conftest import (ADMIN_A, ADMIN_B, CASE_IDS, ORG_A, ORG_B, PASSWORD, ROOT, STUDENT_A, STUDENT_B, SUPER_ADMIN)
from test_attempts import ANSWERS, MINUTES, PAGE, QUESTION, advance, begin, chat, finish, order, start

NOBODY = "33333333-3333-4333-8333-333333333333"


# ── Nothing without sign-in ──────────────────────────
STUDENT_ROUTES = [("GET", "/api/me"), ("GET", "/api/cases"), ("GET", f"/api/cases/{NOBODY}"),
                  ("GET", "/api/attempts"), ("POST", "/api/attempts"), ("GET", f"/api/attempts/{NOBODY}"),
                  ("POST", f"/api/attempts/{NOBODY}/orders"), ("POST", f"/api/attempts/{NOBODY}/chat"),
                  ("POST", f"/api/attempts/{NOBODY}/finish"), ("POST", f"/api/attempts/{NOBODY}/open"),
                  ("POST", f"/api/attempts/{NOBODY}/answers"), ("POST", f"/api/attempts/{NOBODY}/advance"),
                  ("POST", f"/api/attempts/{NOBODY}/pause"), ("POST", f"/api/attempts/{NOBODY}/resume"), ("POST", f"/api/attempts/{NOBODY}/review"),
                  ("GET", f"/api/attempts/{NOBODY}/assets/{NOBODY}"), ("POST", "/api/feedback"),
                  ("GET", "/api/exams"), ("GET", f"/api/exams/{NOBODY}"), ("POST", f"/api/exams/{NOBODY}/start")]
STAFF_ROUTES = [("GET", "/api/admin/me"), ("GET", "/api/admin/students"), ("POST", "/api/admin/student-tokens"),
                ("POST", f"/api/admin/students/{STUDENT_A}/revoke-token"),
                ("POST", f"/api/admin/students/{STUDENT_A}/reset-password"),
                ("GET", f"/api/admin/students/{STUDENT_A}/attempts"), ("GET", f"/api/admin/attempts/{NOBODY}"),
                ("GET", f"/api/admin/attempts/{NOBODY}/assets/{NOBODY}"), ("POST", f"/api/admin/attempts/{NOBODY}/annul"),
                ("POST", f"/api/admin/attempts/{NOBODY}/grade"), ("POST", f"/api/admin/attempts/{NOBODY}/review-again"),
                ("GET", "/api/admin/cases"), ("POST", "/api/admin/cases"), ("POST", "/api/admin/cases/import"),
                ("GET", "/api/admin/case-editor"), ("GET", "/api/admin/case-template"),
                *[(method, f"/api/admin/case-versions/{NOBODY}{path}") for method, path in (
                    ("GET", ""), ("PUT", ""), ("POST", "/draft"), ("POST", "/copy"), ("POST", "/discard"), ("GET", "/preview/easy"),
                    ("POST", "/approve"), ("POST", "/publish"), ("POST", "/archive"), ("POST", "/restore"), ("POST", "/assets"),
                    ("GET", f"/assets/{NOBODY}"), ("DELETE", f"/assets/{NOBODY}"), ("POST", "/suggest-criteria"))],
                ("GET", "/api/admin/feedback"), ("PUT", f"/api/admin/feedback/{NOBODY}/status"),
                ("GET", "/api/admin/groups"), ("POST", "/api/admin/groups"), ("POST", f"/api/admin/groups/{NOBODY}/members"),
                ("DELETE", f"/api/admin/groups/{NOBODY}"), ("POST", "/api/admin/students/import"), ("POST", "/api/admin/students/create"),
                ("GET", "/api/admin/practice"), ("PUT", f"/api/admin/practice/{NOBODY}"),
                ("GET", "/api/admin/exams"), ("POST", "/api/admin/exams"), ("GET", "/api/admin/exam-options"),
                ("GET", f"/api/admin/exams/{NOBODY}"), ("PUT", f"/api/admin/exams/{NOBODY}"),
                ("GET", "/api/admin/system/staff"), ("POST", "/api/admin/system/staff"), ("POST", f"/api/admin/system/staff/{NOBODY}/reset-password"),
                ("POST", f"/api/admin/system/staff/{NOBODY}/active"), ("GET", "/api/admin/system/organizations"),
                ("POST", "/api/admin/system/organizations"), ("PUT", f"/api/admin/system/organizations/{NOBODY}"),
                ("GET", "/api/admin/system/settings"), ("PUT", "/api/admin/system/settings"), ("GET", "/api/admin/system/log"),
                *[("GET", f"/api/admin/analytics{path}") for path in ("", "/options", "/attempts", "/export.csv")],
                *[("POST", f"/api/admin/exams/{NOBODY}/{step}") for step in ("assign", "cancel", "publish", f"participants/{NOBODY}")]]
OPEN_ROUTES = {("GET", "/health"), ("HEAD", "/health"), ("GET", "/api/db-ping"), ("GET", "/"), ("HEAD", "/"),
               ("GET", "/{page}"), ("HEAD", "/{page}"), ("POST", "/api/login"), ("POST", "/api/change-password"),
               ("POST", "/api/logout"), ("POST", "/api/admin/login"), ("POST", "/api/admin/logout"),
               ("POST", "/api/admin/change-password")}
BODY = {"questions": QUESTION, "stage": "exam", "keys": ["vitals"], "message": "x", "status": "new"}


def test_every_route_is_covered_here():
    """A new address must be added to one of the lists above."""
    from api.main import app
    actual = {(m, r.path) for r in app.routes for m in r.methods}
    listed = {(m, r.path) for r in app.routes for m, path in STUDENT_ROUTES + STAFF_ROUTES
              if m in r.methods and r.path_regex.match(path) and r.path != "/{page}"}
    assert actual - OPEN_ROUTES == listed


@pytest.mark.parametrize("method, path", STUDENT_ROUTES + STAFF_ROUTES)
def test_sign_in_is_required(app, api, method, path):
    assert api.request(method, path, json=None if method == "GET" else BODY).status_code == 401
    cookie = STAFF_COOKIE if "/admin/" in path else STUDENT_COOKIE
    api.cookies.set(cookie, "invented")
    assert api.request(method, path, json=None if method == "GET" else BODY).status_code == 401


@pytest.mark.parametrize("routes, owner, cookie", [
    (STUDENT_ROUTES, {"admin_id": ADMIN_A}, STUDENT_COOKIE), (STAFF_ROUTES, {"student_id": STUDENT_A}, STAFF_COOKIE)])
def test_a_session_works_only_for_its_role(sign_in, api, routes, owner, cookie):
    """Even if somebody puts their student session into the staff cookie."""
    [secret] = sign_in(**owner).cookies.values()
    api.cookies.set(cookie, secret)
    for method, path in routes:
        assert api.request(method, path, json=None if method == "GET" else BODY).status_code == 401, path


def test_ended_sessions_do_not_work(app, student, staff):
    for client, path, table in [(student, "/api/me", "students"), (staff, "/api/admin/me", "admins")]:
        session = app.db.tables["sessions"][0 if table == "students" else 1]
        assert client.get(path).status_code == 200
        for column, value in [("expires_at", "2020-01-01T00:00:00+00:00"), ("revoked_at", "2026-01-01T00:00:00+00:00")]:
            before, session[column] = session[column], value
            assert client.get(path).status_code == 401
            session[column] = before
        app.db.tables[table][0]["is_active"] = False
        assert client.get(path).status_code == 401


# ── Case content ─────────────────────────────────────
@pytest.mark.parametrize("path", [
    "/README.md", "/api/main.py", "/tests/conftest.py", "/.gitignore", "/cases/index.json", f"/cases/{CASE_IDS[0]}.json",
    f"/images/cases/{CASE_IDS[1]}/ct-adrenal.png", "/images/../api/main.py", "/docs", "/redoc", "/openapi.json",
    "/api/catalogue.json"])
def test_repository_files_and_api_docs_are_not_served(student, path):
    assert student.get(path).status_code == 404


def test_pages_name_no_case(api):
    for name in ("index.html", "exam.html", "admin.html", "cases.html", "staff.js", "exams.html", "groups.html", "system.html", "password.html"):
        text = api.get(f"/{name}").text
        assert not any(slug in text for slug in CASE_IDS)


def test_student_never_receives_hidden_case_content(app, student):
    """The answers, the patient's facts and unopened results do not appear in any response."""
    import json
    for slug in CASE_IDS:
        case = json.loads((ROOT / f"cases/{slug}.json").read_text(encoding="utf-8"))["en"]
        listed, case_id = student.get("/api/cases").text, app.case_id(slug)
        intro = student.get(f"/api/cases/{case_id}").text
        started = begin(app, student, slug)
        attempt_id = started.json()["attempt_id"]
        asked = chat(student, attempt_id, *QUESTION).text
        ordered = order(student, attempt_id, "labs", ["troponin"]).text
        reopened = student.post(f"/api/attempts/{attempt_id}/open", json={"page": PAGE}).text
        history = student.get("/api/attempts").text
        seen = json.dumps([json.loads(t) for t in (listed, intro, started.text, ordered, asked, reopened, history)], ensure_ascii=False)
        hidden = [case["correct_diagnosis"], *case["key_points"], case["persona"], case["case_title"], slug,
                  *(v for v in case["history"].values() if v),
                  *(str(r["v"]) for s in ("exam", "labs") for x in case[s].values() for r in x.get("rows") or []
                    if len(str(r["v"])) > 12)]
        assert hidden and [h for h in hidden if json.dumps(h, ensure_ascii=False)[1:-1] in seen] == []


def test_images_open_only_after_the_order_and_only_for_the_owner(app, student, other_student, staff, sign_in):
    attempt_id = start(app, student, CASE_IDS[0])
    asset = next(a for a in app.db.tables["case_assets"] if a["source_path"].endswith("ct-adrenal.png")
                 and CASE_IDS[0] in a["source_path"])
    other_case = next(a for a in app.db.tables["case_assets"] if CASE_IDS[1] in a["source_path"])
    url = f"/api/attempts/{attempt_id}/assets/{asset['id']}"
    assert student.get(url).status_code == 404

    [result] = order(student, attempt_id, "labs", ["adrenal_ct"]).json()["results"]
    assert [i["src"] for i in result["images"]] == [url]
    image = student.get(url)
    assert image.content == (ROOT / asset["source_path"]).read_bytes()
    assert (image.headers["content-type"], image.headers["cache-control"]) == ("image/png", "no-store")
    assert student.get(f"/api/attempts/{attempt_id}/assets/{other_case['id']}").status_code == 404
    assert other_student.get(url).status_code == 404

    staff_url = url.replace("/api/", "/api/admin/")
    assert staff.get(staff_url).status_code == 200
    assert sign_in(admin_id=ADMIN_B).get(staff_url).status_code == 404


def test_cases_of_another_organisation(app, student, other_student):
    app.db.tables["cases"][0]["organization_id"] = ORG_B
    app.db.tables["cases"][1]["is_active"] = False
    app.db.tables["case_versions"][2]["status"] = "draft"
    ids = [c["id"] for c in app.db.tables["cases"]]
    assert [c["id"] for c in student.get("/api/cases").json()] == ids[3:]
    assert [c["id"] for c in other_student.get("/api/cases").json()] == [ids[0], *ids[3:]]
    for case_id in ids[:3]:
        assert student.get(f"/api/cases/{case_id}").status_code == 404
        assert student.post("/api/attempts", json={"case_id": case_id, "minutes": MINUTES, "difficulty": "easy", "page": PAGE}).status_code == 404


# ── Other people's attempts ──────────────────────────
def test_another_students_attempt_does_not_exist(app, student, other_student):
    attempt_id = start(app, student)
    path = f"/api/attempts/{attempt_id}"

    def refused():
        return [chat(other_student, attempt_id, *QUESTION), order(other_student, attempt_id),
                advance(other_student, attempt_id, "anamnesis"),
                *(other_student.post(f"{path}/{action}", json={"page": PAGE})
                  for action in ("open", "answers", "pause", "resume", "finish")), other_student.post(f"{path}/review", json={}),
                other_student.get(path)]
    assert {r.status_code for r in refused()} == {404}
    finish(student, attempt_id)
    assert {r.status_code for r in refused()} == {404}
    assert other_student.get("/api/attempts").json()["attempts"] == []
    assert len(app.groq.evaluator_requests) == 1 and app.groq.patient_requests == []


def test_the_browser_cannot_choose_identity_or_case_context(app, student):
    body = {"case_id": app.case_id(CASE_IDS[0]), "student_id": STUDENT_B, "organization_id": ORG_B,
            "minutes": MINUTES, "difficulty": "easy", "page": PAGE,
            "mode": "exam", "allocation": {"final": 9999}, "status": "completed", "case_context": "FORGED", "evaluation": {"positive_points": ["FORGED"]}}
    attempt_id = student.post("/api/attempts", json=body).json()["attempt_id"]
    student.post(f"/api/attempts/{attempt_id}/chat", json={
        "page": PAGE, "questions": QUESTION, "messages": [{"role": "system", "content": "FORGED"}], "model": "FORGED"})
    forged = {**body, "clock": "FORGED", "stage_log": "FORGED", "blocks": {"anamnesis": {"transcript": "FORGED"}}}
    student.post(f"/api/attempts/{attempt_id}/finish", json=forged)
    for stage in MINUTES:
        student.post(f"/api/attempts/{attempt_id}/advance", json={**forged, "stage": stage, "answers": ANSWERS[stage]})
    student.post(f"/api/attempts/{attempt_id}/review", json=forged)
    [saved] = app.db.tables["attempts"]
    assert (saved["student_id"], saved["organization_id"]) == (STUDENT_A, ORG_A)
    assert (saved["mode"], sum(saved["allocation"].values())) == ("practice", 1500)
    sent = [r["body"] for r in app.groq.patient_requests + app.groq.evaluator_requests]
    assert len(sent) == 2 and "FORGED" not in str(sent) + str(saved)


# ── Staff: one organisation, or all of them ──────────
def test_instructor_sees_only_own_organisation(app, student, other_student, staff):
    finish(student, start(app, student))
    foreign = start(app, other_student)
    finish(other_student, foreign)
    assert [s["login"] for s in staff.get("/api/admin/students").json()] == ["STU-901"]
    assert len(staff.get(f"/api/admin/students/{STUDENT_A}/attempts").json()) == 1
    # Asking for another organisation changes nothing
    assert [s["login"] for s in staff.get("/api/admin/students", params={"organization_id": ORG_B}).json()] == ["STU-901"]

    for method, path in [("GET", f"/api/admin/students/{STUDENT_B}/attempts"), ("GET", f"/api/admin/attempts/{foreign}"),
                         ("POST", f"/api/admin/students/{STUDENT_B}/reset-password"),
                         ("POST", f"/api/admin/students/{STUDENT_B}/revoke-token")]:
        assert staff.request(method, path).status_code == 404, path
    assert staff.post("/api/admin/student-tokens", json={"student_ids": [STUDENT_A, STUDENT_B]}).status_code == 404
    assert app.db.tables["student_tokens"] == app.db.tables["audit_log"] == []


def test_super_admin_sees_all_organisations(app, other_student, sign_in):
    boss = sign_in(admin_id=SUPER_ADMIN)
    foreign = start(app, other_student)
    finish(other_student, foreign)
    assert [s["login"] for s in boss.get("/api/admin/students").json()] == ["STU-901", "STU-902"]
    assert boss.get(f"/api/admin/attempts/{foreign}").json()["student_id"] == STUDENT_B


def test_instructor_without_an_organisation_sees_nothing(app, staff):
    app.db.tables["admins"][0]["organization_id"] = None
    app.db.tables["students"][0]["organization_id"] = None
    assert staff.get("/api/admin/students").status_code == 403
    assert staff.get(f"/api/admin/students/{STUDENT_A}/attempts").status_code == 404


def test_feedback_stays_inside_the_organisation(app, student, other_student, staff, sign_in):
    student.post("/api/feedback", json={"message": "from A", "student_id": STUDENT_B, "page": "p" * 300})
    other_student.post("/api/feedback", json={"message": "from B"})
    app.db.tables["feedback"].append({"id": NOBODY, "message": "old anonymous", "page": "", "status": "new",
                                      "student_id": None, "organization_id": None, "created_at": "2026-01-01"})
    [own] = staff.get("/api/admin/feedback").json()
    assert (own["login"], own["message"], len(own["page"])) == ("STU-901", "from A", 200)
    boss = sign_in(admin_id=SUPER_ADMIN)
    assert [f["message"] for f in boss.get("/api/admin/feedback").json()] == ["from B", "from A", "old anonymous"]

    def resolve(client, row):
        return client.put(f"/api/admin/feedback/{row['id']}/status", json={"status": "resolved"}).status_code
    rows = app.db.tables["feedback"]
    assert [resolve(staff, r) for r in rows] == [200, 404, 404]
    assert [r["status"] for r in rows] == ["resolved", "new", "new"]
    assert resolve(boss, rows[2]) == 200


# ── Access tokens ────────────────────────────────────
def issue(client, *ids):
    return client.post("/api/admin/student-tokens", json={"student_ids": ids or [STUDENT_A]})


def test_token_sign_in(app, api, staff):
    issued = issue(staff).json()
    login, token = (issued["tokens"][0][k] for k in ("login", "token"))
    assert login == "STU-901" and re.fullmatch(r"([a-hjkmnp-z2-9]{5}-){3}[a-hjkmnp-z2-9]{5}", token)
    assert api.post("/api/login", json={"token": f" {token.upper().replace('-', ' ')} "}).json() == {
        "login": "STU-901", "must_change_password": False}
    assert api.get("/api/me").json() == {"login": "STU-901"}
    [listed] = staff.get("/api/admin/students").json()
    assert listed["token"]["state"] == "active" and listed["token"]["last_used_at"]


@pytest.mark.parametrize("token", ["", None, 5, ["x"], "wrong", "abcde-abcde-abcde-abcde", "x" * 5000])
def test_wrong_tokens(app, api, staff, token):
    issue(staff)
    assert api.post("/api/login", json={"token": token}).status_code == 401
    assert "set-cookie" not in api.post("/api/login", json={"token": token}).headers


def test_new_token_replaces_token_password_and_sessions(app, connect, staff):
    with_password = connect()
    assert with_password.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 200
    first = issue(staff).json()["tokens"][0]["token"]
    assert with_password.get("/api/me").status_code == 401
    r = connect().post("/api/login", json={"login": "STU-901", "password": PASSWORD})
    assert r.status_code == 401 and "access token" in r.json()["detail"]

    with_token = connect()
    assert with_token.post("/api/login", json={"token": first}).status_code == 200
    second = issue(staff).json()["tokens"][0]["token"]
    assert with_token.get("/api/me").status_code == 401
    assert connect().post("/api/login", json={"token": first}).status_code == 401
    assert connect().post("/api/login", json={"token": second}).status_code == 200


def test_revoked_and_expired_tokens(app, connect, staff):
    token = issue(staff).json()["tokens"][0]["token"]
    client = connect()
    client.post("/api/login", json={"token": token})
    assert staff.post(f"/api/admin/students/{STUDENT_A}/revoke-token").status_code == 200
    assert client.get("/api/me").status_code == 401
    assert connect().post("/api/login", json={"token": token}).status_code == 401
    assert connect().post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401
    assert staff.get("/api/admin/students").json()[0]["token"]["state"] == "revoked"

    token = issue(staff).json()["tokens"][0]["token"]
    app.db.tables["student_tokens"][-1]["expires_at"] = "2026-01-01T00:00:00+00:00"
    assert connect().post("/api/login", json={"token": token}).status_code == 401
    assert staff.get("/api/admin/students").json()[0]["token"]["state"] == "expired"


def test_a_session_does_not_outlive_its_token(app, api, staff):
    from datetime import datetime, timedelta, timezone
    token = issue(staff).json()["tokens"][0]["token"]
    soon = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    app.db.tables["student_tokens"][0]["expires_at"] = soon
    api.post("/api/login", json={"token": token})
    assert app.db.tables["sessions"][-1]["expires_at"] == soon


def test_secrets_are_not_stored(app, api, staff):
    token = issue(staff).json()["tokens"][0]["token"]
    api.post("/api/login", json={"token": token})
    api.post("/api/admin/login", json={"login": "ADM-91", "password": PASSWORD})
    stored = str({k: v for k, v in app.db.tables.items() if k != "case_assets"})
    secrets = [token, token.replace("-", ""), PASSWORD, *api.cookies.values()]
    assert len(secrets) == 5 and not any(s in stored for s in secrets)
    assert digest(token.replace("-", "")) in stored


def test_token_changes_are_recorded(app, staff):
    issue(staff)
    staff.post(f"/api/admin/students/{STUDENT_A}/revoke-token")
    assert [(a["admin_id"], a["organization_id"], a["action"], a["details"]) for a in app.db.tables["audit_log"]] == [
        (ADMIN_A, ORG_A, "student_tokens_issued", {"students": ["STU-901"]}),
        (ADMIN_A, ORG_A, "student_token_revoked", {"students": ["STU-901"]})]
    app.db.fail_inserts_into = {"audit_log"}
    issued_before = len(app.db.tables["student_tokens"])
    assert issue(staff).status_code == 503  # what cannot be recorded does not happen
    assert len(app.db.tables["student_tokens"]) == issued_before


# ── Requests from other sites, sizes, headers ────────
def test_other_sites_cannot_act_for_a_signed_in_student(app, student):
    body = {"message": "x"}
    assert student.post("/api/feedback", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert student.post("/api/feedback", json=body, headers={"Origin": "null"}).status_code == 403
    assert student.post("/api/feedback", content='{"message": "x"}', headers={"Content-Type": "text/plain"}).status_code == 415
    assert app.db.tables["feedback"] == []
    assert student.post("/api/feedback", json=body, headers={"Origin": app.url}).status_code == 200
    assert "access-control-allow-origin" not in student.get("/api/me", headers={"Origin": "https://evil.example"}).headers


def test_session_cookie_flags(api):
    for path, login in [("/api/login", "STU-901"), ("/api/admin/login", "ADM-91")]:
        cookie = api.post(path, json={"login": login, "password": PASSWORD}).headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=43" in cookie


def test_secure_cookie_is_the_default(monkeypatch):
    import importlib
    from api import config
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    assert importlib.reload(config).COOKIE_SECURE is True


def test_oversized_and_malformed_requests(student):
    assert student.post("/api/feedback", json={"message": "x" * 300_000}).status_code == 413
    for content in ("{", "[]", b'{"message": "\xff"}', '{"message": "a\\u0000"}', '{"message": "\\ud800"}', '{"message": 5}'):
        assert student.post("/api/feedback", content=content,
                            headers={"Content-Type": "application/json"}).status_code == 400, content


def test_headers(api):
    r = api.get("/api/me")
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_database_failure_is_reported_plainly(app, student):
    app.db.fail_inserts_into = {"attempts"}
    r = begin(app, student)
    assert (r.status_code, r.json()) == (503, {"detail": "The database is not available. Please try again in a minute."})
