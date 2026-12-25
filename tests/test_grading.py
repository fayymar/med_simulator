"""The queue of evaluations, corrections by instructors, and the results of exams. The evaluator is a script."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from conftest import ADMIN_B, ROOT
from fakes import DROP
from rubric_tools import SLUG, attempt, graded, grader, job, rubric, set_rubric, until
from test_attempts import finish, start, submit


# ── The queue ────────────────────────────────────────
def test_work_is_evaluated_without_the_student_waiting(app, student):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    submit(student, start(app, student))
    until(lambda: attempt(app)["status"] == "completed")
    until(lambda: job(app)["state"] == "done")
    assert attempt(app)["score"] == 100


def test_a_failure_is_tried_again_by_itself(app, student):
    good = grader()
    result = graded(app, student, rubric(), lambda body: DROP if len(app.groq.evaluator_requests) < 3 else good(body))
    assert result["grade"]["total"] == 100
    until(lambda: job(app)["state"] == "done")
    assert (job(app)["tries"], job(app)["last_error"]) == (3, None)


def test_staff_see_failed_reviews_and_can_ask_again(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = (503, {})
    attempt_id = start(app, student)
    finish(student, attempt_id)
    assert staff.get("/api/admin/students").json()[0]["reviews_failed"] == 1
    grading = staff.get(f"/api/admin/attempts/{attempt_id}").json()["grading"]
    assert (grading["state"], grading["tries"]) == ("failed", 3)
    app.groq.evaluator_reply = grader()
    assert staff.post(f"/api/admin/attempts/{attempt_id}/review-again", json={}).status_code == 200
    until(lambda: job(app)["state"] == "done")
    assert staff.get("/api/admin/students").json()[0]["reviews_failed"] == 0
    assert staff.post(f"/api/admin/attempts/{attempt_id}/review-again", json={}).status_code == 409  # never made anew


@pytest.mark.parametrize("tries, state", [(1, "done"), (3, "failed")])
def test_a_job_of_a_server_that_died_is_taken_again(app, student, tries, state):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = (503, {})
    finish(student, start(app, student))
    app.groq.evaluator_reply = grader()
    hour = timedelta(hours=1)
    job(app).update(tries=tries, due_at=(datetime.now(timezone.utc) + hour).isoformat(), state="running")
    time.sleep(0.6)
    assert job(app)["state"] == "running"  # its server may still be working
    job(app)["due_at"] = (datetime.now(timezone.utc) - hour).isoformat()
    until(lambda: job(app)["state"] == state)


def test_an_evaluation_saved_by_another_server_stays(app, student):
    def late(body):
        attempt(app).update(status="completed", evaluation={"kind": "review", "positive_points": ["FIRST"], "negative_points": []})
        return grader()(body)
    assert graded(app, student, rubric(), late)["evaluation"]["positive_points"] == ["FIRST"]


def test_a_stopping_server_gives_the_job_back(app, student):
    """A second server takes the job, is stopped in the middle, and the first one finishes the work at once."""
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = (503, {})
    finish(student, start(app, student))
    release = []

    def slow(body):
        if not release:
            release.append(1)
            other.send_signal(signal.SIGTERM)
            time.sleep(1.5)
        return grader()(body)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "GROQ_API_KEY": "k", "GROQ_URL": f"{app.groq.url}/x", "SUPABASE_URL": app.db.url, "SUPABASE_SERVICE_KEY": "sb_secret_test",
           "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "GRADING_CHECK_SECONDS": "0.02"}
    other = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(port), "--log-level", "warning"],
                             cwd=ROOT, env=env)
    try:
        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{port}/health", trust_env=False)
                break
            except httpx.TransportError:
                time.sleep(0.1)
        app.groq.evaluator_reply = slow
        job(app).update(state="pending", tries=1, due_at=datetime.now(timezone.utc).isoformat())
        until(lambda: job(app)["state"] == "done")
        other.wait(timeout=10)
    finally:
        other.kill()
    assert attempt(app)["score"] == 100


def test_annulled_work_is_not_evaluated(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = (503, {})
    attempt_id = start(app, student)
    finish(student, attempt_id)
    asked = len(app.groq.evaluator_requests)
    staff.post(f"/api/admin/attempts/{attempt_id}/annul", json={"reason": "Power cut"})
    assert job(app)["state"] == "cancelled"
    assert staff.post(f"/api/admin/attempts/{attempt_id}/review-again", json={}).status_code == 409
    assert student.post(f"/api/attempts/{attempt_id}/review", json={"retry": True}).status_code == 409
    time.sleep(0.5)
    assert len(app.groq.evaluator_requests) == asked


# ── Corrections ──────────────────────────────────────
def correction(app, number=0, reason="Fairer so", comments=None, **scores):
    before = app.db.tables["grade_revisions"][-1]["after"]["scores"] if number else attempt(app)["evaluation"]["scores"]
    return {"number": number, "scores": {**before, **scores}, "comments": comments or {}, "comment": "GENERAL", "reason": reason}


def test_an_instructor_corrects_the_scores(app, student, staff):
    graded(app, student, rubric(threshold=80), grader({"c_final_main": {"points": 0}}))
    original, path = json.dumps(attempt(app)["evaluation"]), f"/api/admin/attempts/{attempt(app)['id']}"
    assert attempt(app)["score"] == 70 and not attempt(app)["passed"]
    assert staff.post(f"{path}/grade", json=correction(app, final=50.5, comments={"final": "STAGE-COMMENT"})).status_code == 200
    assert staff.post(f"{path}/grade", json=correction(app, 1, reason="Second look", final=20)).status_code == 200

    detail = staff.get(path).json()
    assert [(r["number"], r["by"], r["before"]["total"], r["after"]["total"], r["reason"]) for r in detail["revisions"]] == [
        (1, "ADM-91", 70, 85.2, "Fairer so"), (2, "ADM-91", 85.2, 76, "Second look")]
    assert json.dumps(attempt(app)["evaluation"]) == original and detail["evaluation"]["total"] == 70
    seen = student.get(f"/api/attempts/{attempt(app)['id']}")
    grade = seen.json()["grade"]
    assert (grade["total"], grade["passed"], grade["comment"], bool(grade["corrected_at"])) == (76, False, "GENERAL", True)
    assert "Fairer so" not in seen.text and "ADM-91" not in seen.text  # who and why is for the staff


@pytest.mark.parametrize("change, status", [
    ({"number": 1}, 409), ({"number": None}, 409), ({"reason": " "}, 400), ({"scores": {"final": 50}}, 400), ({"scores": None}, 400),
    ({"comments": {"x": "y"}}, 400), ({"comments": {"final": 5}}, 400)])
def test_invalid_corrections(app, student, staff, change, status):
    graded(app, student, rubric())
    r = staff.post(f"/api/admin/attempts/{attempt(app)['id']}/grade", json={**correction(app), **change})
    assert r.status_code == status and app.db.tables["grade_revisions"] == [] and attempt(app)["score"] == 100


@pytest.mark.parametrize("score", [-1, 100.1, "50", True, None, 50.55])
def test_invalid_scores(app, student, staff, score):
    graded(app, student, rubric())
    assert staff.post(f"/api/admin/attempts/{attempt(app)['id']}/grade", json=correction(app, final=score)).status_code == 400


def test_only_instructors_of_the_organisation_correct_scores(app, student, sign_in):
    graded(app, student, rubric())
    for path in ("grade", "review-again"):
        assert sign_in(admin_id=ADMIN_B).post(f"/api/admin/attempts/{attempt(app)['id']}/{path}", json=correction(app)).status_code == 404


# ── Exams (made in phase 6) ──────────────────────────
def test_the_result_of_an_exam_waits_for_publication(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    attempt_id = start(app, student)
    attempt(app)["mode"] = "exam"
    r = finish(student, attempt_id)
    assert (r.status_code, r.json()["code"]) == (409, "withheld")
    until(lambda: attempt(app)["status"] == "completed")
    detail, history = student.get(f"/api/attempts/{attempt_id}").json(), student.get("/api/attempts").json()["attempts"][0]
    assert (detail["status"], detail["evaluation"], detail["grade"]) == ("submitted", None, None)
    assert (history["status"], history["score"], history["passed"]) == ("submitted", None, None)
    assert staff.get(f"/api/admin/attempts/{attempt_id}").json()["grade"]["total"] == 100

    attempt(app)["published_at"] = "2027-02-12T10:00:00+00:00"
    assert student.get(f"/api/attempts/{attempt_id}").json()["grade"]["total"] == 100
    staff.post(f"/api/admin/attempts/{attempt_id}/grade", json=correction(app, final=0))
    assert student.get(f"/api/attempts/{attempt_id}").json()["grade"] is None  # to be published again
