"""An attempt from start to review, over HTTP against local fakes."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import CASE_IDS, ORG_A, ROOT, STUDENT_A
from fakes import DROP

NO_REPLY = "Sorry, I didn't catch that..."


def q(n, text=None):
    return {"id": f"44444444-4444-4444-8444-{n:012d}", "text": text or f"Question {n}?"}


QUESTION = [q(0, "What brings you here?")]


def start(app, client, slug=CASE_IDS[0]):
    return client.post("/api/attempts", json={"case_id": app.case_id(slug)}).json()["attempt_id"]


def chat(client, attempt_id, *questions):
    return client.post(f"/api/attempts/{attempt_id}/chat", json={"questions": list(questions)})


def order(client, attempt_id, stage="exam", keys=("vitals",)):
    return client.post(f"/api/attempts/{attempt_id}/orders", json={"stage": stage, "keys": list(keys)})


ANSWERS = {
    "anamnesis": {"duration_seconds": 300}, "exam": {"duration_seconds": 180},
    "preliminary_diagnosis": {"duration_seconds": 180, "text": "PRELIM-MARK"},
    "labs": {"duration_seconds": 360, "task_answer": "TASK-ANSWER-MARK"},
    "final": {"duration_seconds": 780, "diagnosis": "DIAGNOSIS-MARK", "treatment_plan": "PLAN-MARK"},
}


def finish(client, attempt_id, answers=ANSWERS):
    assert client.post(f"/api/attempts/{attempt_id}/finish", json=answers).json() == {"ok": True}
    return client.post(f"/api/attempts/{attempt_id}/review", json={})


# ── Dialogue ─────────────────────────────────────────
def sent(app):
    """The dialogue in the last request to the model, without the prompt and the greeting."""
    return [(m["role"], m["content"]) for m in app.groq.patient_requests[-1]["body"]["messages"][2:]]


def test_question_sent_twice_is_answered_once(app, student):
    attempt_id = start(app, student)
    app.groq.patient_replies = ["First answer", "Second answer"]
    first = chat(student, attempt_id, q(1)).json()
    assert first == {"turns": [{"role": "student", "text": "Question 1?"}, {"role": "patient", "text": "First answer"}]}
    assert chat(student, attempt_id, q(1)).json() == first
    assert len(app.groq.patient_requests) == 1

    # The answer to question 1 was lost on its way: it comes back with the next one.
    both = chat(student, attempt_id, q(1), q(2)).json()["turns"]
    assert [t["text"] for t in both] == ["Question 1?", "First answer", "Question 2?", "Second answer"]
    assert sent(app) == [("user", "Question 1?"), ("assistant", "First answer"), ("user", "Question 2?")]


def test_question_survives_a_lost_provider_connection(app, student):
    attempt_id = start(app, student)
    app.groq.patient_replies = [DROP, "Now I hear you"]
    assert chat(student, attempt_id, q(1)).status_code == 502
    assert chat(student, attempt_id, q(1)).json()["turns"][-1]["text"] == "Now I hear you"
    assert sent(app) == [("user", "Question 1?")]


@pytest.mark.parametrize("reply", [(429, {"error": {"message": "secret detail"}}), (200, b"<html>"), (200, {"choices": []})])
def test_provider_errors_are_hidden(app, student, reply):
    app.groq.patient_replies = [reply]
    r = chat(student, start(app, student), q(1))
    assert r.status_code == 200 and r.json()["turns"][-1] == {"role": "patient", "text": NO_REPLY}


def test_two_tabs_do_not_mix_up_the_dialogue(app, student):
    attempt_id = start(app, student)
    with ThreadPoolExecutor(5) as pool:
        codes = [r.status_code for r in pool.map(lambda n: chat(student, attempt_id, q(n)), range(5))]
    assert codes == [200] * 5
    turns = app.db.tables["attempt_messages"]
    assert [t["seq"] for t in turns] == list(range(10))
    assert [t["role"] for t in turns] == ["student", "patient"] * 5


@pytest.mark.parametrize("questions", [
    None, "text", [], ["text"], [{"text": "no id"}], [{"id": "1", "text": "x"}], [q(1, " ")], [q(1, "x" * 6001)],
    [{**q(1), "text": ["x"]}], [q(1), q(1)], [q(n) for n in range(21)]])
def test_invalid_questions(app, student, questions):
    attempt_id = start(app, student)
    assert student.post(f"/api/attempts/{attempt_id}/chat", json={"questions": questions}).status_code == 400
    assert app.db.tables["attempt_messages"] == app.groq.patient_requests == []


def test_long_dialogue_does_not_reach_the_model(app, student):
    attempt_id = start(app, student)
    for n in range(7):
        r = chat(student, attempt_id, q(n, "x" * 6000))
    assert len(app.groq.patient_requests) == 6
    assert r.json()["turns"][-1]["text"] == NO_REPLY


def test_too_many_questions_a_minute(app, student):
    attempt_id = start(app, student)
    chat(student, attempt_id, q(0))
    codes = [chat(student, attempt_id, q(0)).status_code for _ in range(60)]  # answered from the saved dialogue
    assert codes == [200] * 59 + [429]


# ── Orders ───────────────────────────────────────────
def test_order_results(app, student):
    case = json.loads((ROOT / f"cases/{CASE_IDS[0]}.json").read_text(encoding="utf-8"))["en"]
    attempt_id = start(app, student)
    found, missing = order(student, attempt_id, "exam", ["vitals", "gcs", "vitals"]).json()["results"]
    assert found["available"] and found["rows"] == case["exam"]["vitals"]["rows"]
    assert missing == {"key": "gcs", "label": "Glasgow Coma Scale", "available": False}
    order(student, attempt_id, "exam", ["gcs"])  # a repeat is not recorded twice
    assert [(o["item_key"], o["available"]) for o in app.db.tables["attempt_orders"]] == [("vitals", True), ("gcs", False)]


@pytest.mark.parametrize("stage, keys", [("exam", ["troponin"]), ("final", ["vitals"]), (None, ["vitals"]), (["exam"], ["vitals"]),
                                         ("exam", []), ("exam", "vitals"), ("exam", [["vitals"]])])
def test_invalid_orders(app, student, stage, keys):
    attempt_id = start(app, student)
    r = student.post(f"/api/attempts/{attempt_id}/orders", json={"stage": stage, "keys": keys})
    assert r.status_code == 400 and app.db.tables["attempt_orders"] == []


# ── Finish and review ────────────────────────────────
def test_finish_saves_and_reviews(app, student, staff):
    case = json.loads((ROOT / f"cases/{CASE_IDS[0]}.json").read_text(encoding="utf-8"))["en"]
    attempt_id = start(app, student)
    app.groq.patient_replies = ["ANSWER-MARK"]
    chat(student, attempt_id, q(1, "QUESTION-MARK"))
    order(student, attempt_id, "exam", ["vitals"])
    review = finish(student, attempt_id).json()["evaluation"]
    assert review["positive_points"] == ["Stage 1: asked about the main complaint."]

    detail = student.get(f"/api/attempts/{attempt_id}").json()
    assert detail["evaluation"] == review and detail["status"] == "completed"
    assert (detail["diagnosis"], detail["treatment_plan"], detail["duration_seconds"]) == ("DIAGNOSIS-MARK", "PLAN-MARK", 1500)
    assert detail["blocks"]["anamnesis"]["transcript"] == [
        {"role": "patient", "text": case["greeting"]}, {"role": "student", "text": "QUESTION-MARK"},
        {"role": "patient", "text": "ANSWER-MARK"}]
    assert staff.get(f"/api/admin/attempts/{attempt_id}").json() == {**detail, "student_id": STUDENT_A}
    [saved] = app.db.tables["attempts"]
    assert saved["organization_id"] == ORG_A
    assert saved["case_version_id"] in {v["id"] for v in app.db.tables["case_versions"]}

    [request] = app.groq.evaluator_requests
    assert {k: v for k, v in request["body"].items() if k != "messages"} == {
        "model": "openai/gpt-oss-120b", "response_format": {"type": "json_object"}, "temperature": 0.3}
    prompt = request["body"]["messages"][1]["content"]
    marks = [f"Correct diagnosis: {case['correct_diagnosis']}", "student: QUESTION-MARK", "patient: ANSWER-MARK",
             "Vital signs", "PRELIM-MARK", "(nothing ordered)", f"Stage task: {case['stages']['labs']['question']}",
             "Student's answer: TASK-ANSWER-MARK", "Diagnosis: DIAGNOSIS-MARK", "Treatment plan: PLAN-MARK"]
    positions = [prompt.index(m) for m in marks]
    assert positions == sorted(positions)


@pytest.mark.parametrize("reply", [(503, {"error": "overloaded"}), DROP, "not json", '{"positive_points": []}',
                                   '{"positive_points": "x", "negative_points": []}', "[]", '{"positive_points": [{}], "negative_points": []}'])
def test_work_is_kept_when_the_review_fails(app, student, reply):
    attempt_id = start(app, student)
    good, app.groq.evaluator_reply = app.groq.evaluator_reply, reply
    assert finish(student, attempt_id).status_code == 502
    detail = student.get(f"/api/attempts/{attempt_id}").json()
    assert (detail["status"], detail["evaluation"], detail["diagnosis"]) == ("submitted", None, "DIAGNOSIS-MARK")

    app.groq.evaluator_reply = good
    review = student.post(f"/api/attempts/{attempt_id}/review", json={})
    assert review.json()["evaluation"]["positive_points"]
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).json() == review.json()
    assert len(app.groq.evaluator_requests) == 2


def test_failed_save_is_not_reported_as_success(app, student):
    attempt_id = start(app, student)
    app.db.fail_updates_of = {"attempts"}
    assert student.post(f"/api/attempts/{attempt_id}/finish", json=ANSWERS).status_code == 503
    app.db.fail_updates_of = set()
    assert finish(student, attempt_id).status_code == 200


def test_finished_attempt_cannot_be_changed(app, student):
    attempt_id = start(app, student)
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).status_code == 409
    assert student.get(f"/api/attempts/{attempt_id}").status_code == 404  # nothing to show yet
    finish(student, attempt_id)
    finish(student, attempt_id, {"final": {"diagnosis": "CHANGED"}})
    assert app.db.tables["attempts"][0]["diagnosis"] == "DIAGNOSIS-MARK"
    assert chat(student, attempt_id, q(1)).status_code == order(student, attempt_id).status_code == 409


def test_two_reviews_at_once_ask_the_model_once(app, student):
    attempt_id = start(app, student)
    student.post(f"/api/attempts/{attempt_id}/finish", json=ANSWERS)
    with ThreadPoolExecutor(3) as pool:
        codes = [r.status_code for r in pool.map(
            lambda _: student.post(f"/api/attempts/{attempt_id}/review", json={}), range(3))]
    assert codes == [200] * 3 and len(app.groq.evaluator_requests) == 1


@pytest.mark.parametrize("answers", [{"final": "text"}, {"final": {"diagnosis": 5}}, {"final": {"diagnosis": "x" * 20_001}}])
def test_invalid_answers(app, student, answers):
    attempt_id = start(app, student)
    assert student.post(f"/api/attempts/{attempt_id}/finish", json=answers).status_code == 400
    assert app.db.tables["attempts"][0]["status"] == "in_progress"


def test_impossible_durations(app, student):
    attempt_id = start(app, student)
    finish(student, attempt_id, {"exam": {"duration_seconds": -5}, "labs": {"duration_seconds": 10**9},
                                 "final": {"duration_seconds": "9"}})
    assert app.db.tables["attempts"][0]["duration_seconds"] == 1500


def test_history(app, student):
    first, second, unfinished = (start(app, student, slug) for slug in (CASE_IDS[0], CASE_IDS[1], CASE_IDS[2]))
    finish(student, first)
    finish(student, second)
    history = student.get("/api/attempts").json()
    assert [a["id"] for a in history["attempts"]] == [second, first]
    assert set(history["attempts"][0]) == {"id", "case_title", "status", "finished_at", "duration_seconds"}
    assert history["stats"] == {"cases_completed": 2, "total_practice_hours": 0.8}
    assert student.get("/api/attempts/1").status_code == 400


def test_attempts_made_before_phase_1_stay_readable(app, student, staff):
    """They have no case version: it is unknown and stays that way."""
    old = {"id": "55555555-5555-4555-8555-555555555555", "student_id": STUDENT_A, "organization_id": ORG_A,
           "status": "completed", "case_version_id": None, "case_title": "Old case", "finished_at": "2026-12-01",
           "duration_seconds": 60, "diagnosis": "d", "treatment_plan": "p",
           "blocks": {"final": {"diagnosis": "d"}}, "evaluation": {"positive_points": ["good"], "negative_points": []}}
    app.db.tables["attempts"].append(old)
    assert student.get(f"/api/attempts/{old['id']}").json()["blocks"] == old["blocks"]
    assert student.post(f"/api/attempts/{old['id']}/review", json={}).json()["evaluation"] == old["evaluation"]
    assert staff.get(f"/api/admin/attempts/{old['id']}").json()["case_title"] == "Old case"
    assert student.get(f"/api/attempts/{old['id']}/assets/{old['id']}").status_code == 404


def test_new_case_version_does_not_change_a_started_attempt(app, student):
    attempt_id = start(app, student)
    versions = app.db.tables["case_versions"]
    old = next(v for v in versions if v["case_id"] == app.case_id(CASE_IDS[0]))
    content = json.loads(json.dumps(old["content"]))
    content["en"]["persona"] = "NEW-PERSONA"
    old["status"] = "archived"
    versions.append({**old, "id": "66666666-6666-4666-8666-666666666666", "version": 2, "status": "published", "content": content})
    chat(student, attempt_id, q(1))
    chat(student, start(app, student), q(1))
    prompts = [r["body"]["messages"][0]["content"] for r in app.groq.patient_requests]
    assert ["NEW-PERSONA" in p for p in prompts] == [False, True]


def test_catalogue_matches_the_cases():
    from api.cases import LABELS
    for slug in CASE_IDS:
        case = json.loads((ROOT / f"cases/{slug}.json").read_text(encoding="utf-8"))["en"]
        assert set(case["exam"]) <= set(LABELS["exam"]) and set(case["labs"]) <= set(LABELS["labs"])
    assert all(re.fullmatch(r"[a-z0-9_]+", key) for labels in LABELS.values() for key in labels)
