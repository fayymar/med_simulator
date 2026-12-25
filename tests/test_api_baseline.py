"""How the backend behaves today, checked over HTTP against local fakes."""
import re

import pytest

from conftest import ADMIN_A, CASE_IDS, ORG_A, ORG_B, PASSWORD, STUDENT_A, STUDENT_B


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


@pytest.mark.parametrize("path", ["/README.md", "/api/main.py", "/tests/conftest.py", "/.gitignore", "/cases/../api/main.py"])
def test_other_repository_files_are_not_served(api, path):
    assert api.get(path).status_code == 404


# ── AI patient proxy ─────────────────────────────────
def conversation(n=2, content="x"):
    roles = ["system"] + ["user", "assistant"] * n
    return [{"role": r, "content": content} for r in roles[:n]]


def test_chat_ignores_client_model_and_parameters(app, api):
    messages = conversation(2)
    r = api.post("/api/chat", json={"messages": messages, "model": "other", "temperature": 2,
                                    "max_completion_tokens": 99999, "stream": True, "tools": []})
    assert r.json() == {"choices": [{"message": {"role": "assistant", "content": "I don't know, doctor."}}]}
    assert app.groq.patient_requests[0]["body"] == {
        "model": "openai/gpt-oss-120b", "messages": messages, "temperature": 0.4,
        "reasoning_effort": "low", "max_completion_tokens": 600}
    assert app.groq.patient_requests[0]["headers"]["Authorization"] == "Bearer test-key"


def test_chat_drops_extra_message_fields(app, api):
    api.post("/api/chat", json={"messages": [{"role": "system", "content": "s", "name": "n"}]})
    assert app.groq.patient_requests[0]["body"]["messages"] == [{"role": "system", "content": "s"}]


@pytest.mark.parametrize("messages, status", [
    (conversation(80), 200),
    (conversation(81), 400),
    (conversation(2, "x" * 6000), 200),
    (conversation(2, "x" * 6001), 400),
    (conversation(8, "x" * 5000), 200),
    (conversation(8, "x" * 5000) + [{"role": "user", "content": "x"}], 400),
    ([], 400),
    (None, 400),
    ("text", 400),
    (["text"], 400),
    ([{"role": "user", "content": "x"}], 400),
    ([{"role": "system", "content": "x"}, {"role": "system", "content": "x"}], 400),
    ([{"role": "system", "content": "x"}, {"role": "tool", "content": "x"}], 400),
    ([{"role": "system", "content": ["x"]}], 400),
])
def test_chat_conversation_limits(app, api, messages, status):
    assert api.post("/api/chat", json={"messages": messages}).status_code == status
    assert len(app.groq.patient_requests) == (1 if status == 200 else 0)


@pytest.mark.parametrize("reply, status", [((429, {"error": {"message": "secret detail"}}), 429), ((200, b"<html>"), 502)])
def test_chat_hides_provider_errors(app, api, reply, status):
    app.groq.patient_replies = [reply]
    r = api.post("/api/chat", json={"messages": conversation(2)})
    assert (r.status_code, r.json()) == (status, {"error": "AI service error"})


# ── Student sign-in ──────────────────────────────────
@pytest.mark.parametrize("login", ["STU-901", "stu-901", " Stu - 901 "])
def test_login(api, login):
    r = api.post("/api/login", json={"login": login, "password": PASSWORD})
    assert r.status_code == 200
    assert r.json() == {"student_id": STUDENT_A, "login": "STU-901", "must_change_password": False}


@pytest.mark.parametrize("login, password, status", [
    ("STU-901", "wrong", 401), ("STU-999", PASSWORD, 401), ("ADM-91", PASSWORD, 401), ("STU-901", "", 401),
    ("nonsense", PASSWORD, 400), ("STU-901&is_active=eq.false", PASSWORD, 400)])
def test_login_refused(api, login, password, status):
    assert api.post("/api/login", json={"login": login, "password": password}).status_code == status


def test_disabled_student_cannot_sign_in(app, api):
    app.db.tables["students"][0]["is_active"] = False
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401


def test_change_password(api):
    def change(old, new):
        return api.post("/api/change-password", json={"login": "STU-901", "old_password": old, "new_password": new}).status_code
    assert change(PASSWORD, "short") == 400
    assert change(PASSWORD, PASSWORD) == 400
    assert change("wrong", "new-pass-1") == 401
    assert change(PASSWORD, "new-pass-1") == 200
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401
    assert api.post("/api/login", json={"login": "STU-901", "password": "new-pass-1"}).status_code == 200


# ── Finishing and reading attempts ───────────────────
def attempt(**changes):
    return {
        "student_id": STUDENT_A, "case_title": "Test case", "case_context": "CONTEXT-MARK", "duration_seconds": 1800,
        "blocks": {
            "anamnesis": {"transcript": [{"role": "student", "text": "QUESTION-MARK"}, {"role": "patient", "text": "ANSWER-MARK"}]},
            "exam": {"ordered": ["EXAM-MARK"]},
            "preliminary_diagnosis": {"text": "PRELIM-MARK"},
            "labs": {"ordered": [], "task_question": "TASK-MARK", "task_answer": ""},
            "final": {"diagnosis": "DIAGNOSIS-MARK", "treatment_plan": "PLAN-MARK"},
        }, **changes}


def test_finish_attempt_reviews_and_saves(app, api):
    r = api.post("/api/finish-attempt", json=attempt()).json()
    assert r["evaluation"]["positive_points"] == ["Stage 1: asked about the main complaint."]

    [saved] = app.db.tables["attempts"]
    assert saved["id"] == r["attempt_id"]
    assert (saved["student_id"], saved["organization_id"]) == (STUDENT_A, ORG_A)
    assert (saved["diagnosis"], saved["treatment_plan"]) == ("DIAGNOSIS-MARK", "PLAN-MARK")
    assert saved["blocks"] == attempt()["blocks"] and saved["evaluation"] == r["evaluation"]
    assert saved["duration_seconds"] == 1800 and saved["finished_at"]

    [sent] = app.groq.evaluator_requests
    assert app.groq.patient_requests == []
    assert {k: v for k, v in sent["body"].items() if k != "messages"} == {
        "model": "openai/gpt-oss-120b", "response_format": {"type": "json_object"}, "temperature": 0.3}
    prompt = sent["body"]["messages"][1]["content"]
    marks = ["CONTEXT-MARK", "student: QUESTION-MARK", "patient: ANSWER-MARK", "EXAM-MARK", "PRELIM-MARK",
             "(nothing ordered)", "Stage task: TASK-MARK", "Student's answer: (not specified)",
             "Diagnosis: DIAGNOSIS-MARK", "Treatment plan: PLAN-MARK"]
    positions = [prompt.index(m) for m in marks]
    assert positions == sorted(positions)


def test_unreadable_review_still_saves_the_attempt(app, api):
    app.groq.evaluator_reply = "not json"
    r = api.post("/api/finish-attempt", json=attempt()).json()
    assert r["evaluation"] == {"positive_points": [], "negative_points": ["Failed to automatically review the attempt."]}
    assert len(app.db.tables["attempts"]) == 1


@pytest.mark.parametrize("student_id, status", [("", 400), ("abc", 400), ("33333333-3333-4333-8333-333333333333", 404)])
def test_finish_attempt_needs_a_known_student(app, api, student_id, status):
    assert api.post("/api/finish-attempt", json=attempt(student_id=student_id)).status_code == status
    assert app.db.tables["attempts"] == []


def test_history_and_detail(api):
    first = api.post("/api/finish-attempt", json=attempt(case_title="First")).json()["attempt_id"]
    api.post("/api/finish-attempt", json=attempt(case_title="Second"))
    api.post("/api/finish-attempt", json=attempt(student_id=STUDENT_B))

    history = api.get("/api/student-history", params={"student_id": STUDENT_A}).json()
    assert [a["case_title"] for a in history["attempts"]] == ["Second", "First"]
    assert set(history["attempts"][0]) == {"id", "case_title", "diagnosis", "finished_at", "duration_seconds"}
    assert history["stats"] == {"cases_completed": 2, "total_practice_hours": 1.0}

    assert api.get("/api/attempt-detail", params={"attempt_id": first}).json()["case_title"] == "First"
    assert api.get("/api/attempt-detail", params={"attempt_id": ADMIN_A}).status_code == 404
    assert api.get("/api/attempt-detail", params={"attempt_id": "1"}).status_code == 422


# ── Instructors ──────────────────────────────────────
def test_admin_login(app, api):
    r = api.post("/api/admin-login", json={"login": "adm-91", "password": PASSWORD}).json()
    assert (r["admin_id"], r["login"], r["organization_id"]) == (ADMIN_A, "ADM-91", ORG_A)
    assert len(r["token"]) >= 40
    assert api.post("/api/admin-login", json={"login": "ADM-91", "password": "wrong"}).status_code == 401
    assert api.post("/api/admin-login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401


def test_admin_login_is_rate_limited(api):
    codes = [api.post("/api/admin-login", json={"login": "x"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


ADMIN_ROUTES = [("GET", f"/api/admin/students?organization_id={ORG_A}"),
                ("GET", f"/api/admin/student-attempts?student_id={STUDENT_A}"),
                ("POST", "/api/admin/reset-student-password"),
                ("GET", "/api/feedback"), ("PUT", f"/api/feedback/{ADMIN_A}/status")]


@pytest.mark.parametrize("method, path", ADMIN_ROUTES)
def test_admin_routes_need_a_valid_session(app, api, admin_headers, method, path):
    def status(headers):
        return api.request(method, path, headers=headers, json={"student_id": STUDENT_A}).status_code
    assert status({}) == 401
    assert status({"Authorization": "Bearer wrong"}) == 401
    app.db.tables["admins"][0]["session_expires_at"] = "2020-01-01T00:00:00"
    assert status(admin_headers) == 401


def test_admin_sees_only_own_organisation(api, admin_headers):
    api.post("/api/finish-attempt", json=attempt())
    students = api.get("/api/admin/students", params={"organization_id": ORG_A}, headers=admin_headers).json()
    assert students == [{"id": STUDENT_A, "login": "STU-901", "must_change_password": False, "cases_completed": 1}]
    attempts = api.get("/api/admin/student-attempts", params={"student_id": STUDENT_A}, headers=admin_headers).json()
    assert [a["case_title"] for a in attempts] == ["Test case"]

    assert api.get("/api/admin/students", params={"organization_id": ORG_B}, headers=admin_headers).status_code == 403
    assert api.get("/api/admin/student-attempts", params={"student_id": STUDENT_B}, headers=admin_headers).status_code == 403
    assert api.post("/api/admin/reset-student-password", json={"student_id": STUDENT_B}, headers=admin_headers).status_code == 403


def test_reset_student_password(api, admin_headers):
    r = api.post("/api/admin/reset-student-password", json={"student_id": STUDENT_A}, headers=admin_headers)
    temporary = r.json()["temp_password"]
    assert re.fullmatch(r"[a-hjkmnp-z2-9]{4}-[a-hjkmnp-z2-9]{4}", temporary)
    assert api.post("/api/login", json={"login": "STU-901", "password": PASSWORD}).status_code == 401
    assert api.post("/api/login", json={"login": "STU-901", "password": temporary}).json()["must_change_password"] is True


# ── Feedback ─────────────────────────────────────────
def test_feedback(app, api, admin_headers):
    assert api.post("/api/feedback", json={"message": "  "}).status_code == 400
    assert api.post("/api/feedback", json={"message": "m" * 6000, "page": "p" * 300, "student_id": STUDENT_A}).json() == {"ok": True}
    assert api.post("/api/feedback", json={"message": "anonymous", "student_id": "bad"}).json() == {"ok": True}

    anonymous, signed = api.get("/api/feedback", headers=admin_headers).json()
    assert (signed["login"], len(signed["message"]), len(signed["page"]), signed["status"]) == ("STU-901", 5000, 200, "new")
    assert (anonymous["login"], anonymous["student_id"]) == ("", None)

    path = f"/api/feedback/{signed['id']}/status"
    assert api.put(path, json={"status": "resolved"}, headers=admin_headers).json() == {"ok": True}
    assert app.db.tables["feedback"][0]["status"] == "resolved"
    assert api.put(path, json={"status": "anything"}, headers=admin_headers).json() == {"ok": True}
    assert app.db.tables["feedback"][0]["status"] == "new"


def test_only_the_english_schema_is_used(app, api, admin_headers):
    api.post("/api/finish-attempt", json=attempt())
    api.post("/api/feedback", json={"message": "x"})
    api.get("/api/feedback", headers=admin_headers)
    assert app.db.schemas_used == {"medsim_en"}


# ── Case files ───────────────────────────────────────
def test_five_cases_are_listed(api):
    assert [c["id"] for c in api.get("/cases/index.json").json()] == CASE_IDS
    assert len(CASE_IDS) == len(set(CASE_IDS)) == 5
