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


VITALS = "Vital signs (BP, HR, RR, SpO2, t°)"
QUESTION = [q(0, "What brings you here?")]


PAGE = "77777777-7777-4777-8777-777777777777"  # the browser page that works on the attempts
MINUTES = {"anamnesis": 5, "exam": 3, "preliminary_diagnosis": 3, "labs": 6, "final": 8}
ANSWERS = {
    "anamnesis": {"summary": "HISTORY-MARK"}, "exam": {"summary": "EXAM-MARK"},
    "preliminary_diagnosis": {"text": "PRELIM-MARK"}, "labs": {"task_answer": "TASK-ANSWER-MARK"},
    "final": {"diagnosis": "DIAGNOSIS-MARK", "non_clinical_diagnosis": "NON-CLINICAL-MARK", "treatment_plan": "PLAN-MARK"},
}


def begin(app, client, slug=CASE_IDS[0], minutes=MINUTES, page=PAGE, difficulty="intermediate"):
    return client.post("/api/attempts", json={"case_id": app.case_id(slug), "minutes": minutes, "page": page,
                                              "difficulty": difficulty})


def start(app, client, slug=CASE_IDS[0]):
    return begin(app, client, slug).json()["attempt_id"]


def act(client, attempt_id, action, page=PAGE, **body):
    return client.post(f"/api/attempts/{attempt_id}/{action}", json={"page": page, **body})


def advance(client, attempt_id, stage, answers=None, page=PAGE):
    return act(client, attempt_id, "advance", page, stage=stage, answers=ANSWERS[stage] if answers is None else answers)


def go_to(client, attempt_id, stage):
    """Completes the stages before this one; those already closed are left as they are."""
    for earlier in list(MINUTES)[:list(MINUTES).index(stage)]:
        advance(client, attempt_id, earlier)


def chat(client, attempt_id, *questions):
    return act(client, attempt_id, "chat", questions=list(questions))


def order(client, attempt_id, stage="exam", keys=("vitals",)):
    """Goes on to the stage first, if need be."""
    if isinstance(stage, str):
        go_to(client, attempt_id, stage)
    return act(client, attempt_id, "orders", stage=stage, keys=list(keys))


def submit(client, attempt_id):
    go_to(client, attempt_id, "final")
    assert advance(client, attempt_id, "final").json()["clock"] == {"status": "submitted"}


def reopen_ok(client, attempt_id):
    r = act(client, attempt_id, "open")
    return r.status_code == 200 and r.json()["clock"]["status"] == "in_progress"


def finish(client, attempt_id):
    submit(client, attempt_id)
    return client.post(f"/api/attempts/{attempt_id}/review", json={})


def make_old(app, attempt_id):
    """Turns an attempt into one started before phase 2, as the migrations leave it."""
    attempt = next(a for a in app.db.tables["attempts"] if a["id"] == attempt_id)
    attempt.update(allocation=None, stage=None, clock_started_at=None, expires_at=None, page_id=None, difficulty=None,
                   difficulty_version=None)


# ── Dialogue ─────────────────────────────────────────
def sent(app):
    """The dialogue in the last request to the model, without the prompt and the greeting."""
    return [(m["role"], m["content"]) for m in app.groq.patient_requests[-1]["body"]["messages"][2:]]


def test_question_sent_twice_is_answered_once(app, student):
    attempt_id = start(app, student)
    app.groq.patient_replies = ["First answer", "Second answer"]
    first = chat(student, attempt_id, q(1)).json()
    assert first == {"limit_reached": False, "turns": [{"role": "student", "text": "Question 1?"}, {"role": "patient", "text": "First answer"}]}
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
    assert student.post(f"/api/attempts/{attempt_id}/chat", json={"page": PAGE, "questions": questions}).status_code == 400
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
    r = student.post(f"/api/attempts/{attempt_id}/orders", json={"page": PAGE, "stage": stage, "keys": keys})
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
    assert detail["correct_diagnosis"] == case["correct_diagnosis"]
    assert detail["evaluation"] == review and detail["status"] == "completed"
    assert (detail["diagnosis"], detail["treatment_plan"]) == ("DIAGNOSIS-MARK", "PLAN-MARK")
    assert detail["duration_seconds"] < 30
    assert detail["blocks"]["anamnesis"]["transcript"] == [
        {"role": "patient", "text": case["greeting"]}, {"role": "student", "text": "QUESTION-MARK"},
        {"role": "patient", "text": "ANSWER-MARK"}]
    assert staff.get(f"/api/admin/attempts/{attempt_id}").json() == {
        **detail, "student_id": STUDENT_A, "started_at": app.db.tables["attempts"][0]["started_at"], "revisions": [], "exam": None,
        "shown": {"exam": {"materials": None, "results": [{
            "key": "vitals", "label": VITALS, "available": True, "title": VITALS, "images": [],
            "rows": case["exam"]["vitals"]["rows"]}]}},
        "grading": {"state": "done", "tries": 1, "last_error": None, "due_at": app.db.tables["grading_jobs"][0]["due_at"]}}
    [saved] = app.db.tables["attempts"]
    assert saved["organization_id"] == ORG_A
    assert saved["case_version_id"] in {v["id"] for v in app.db.tables["case_versions"]}

    [request] = app.groq.evaluator_requests
    assert {k: v for k, v in request["body"].items() if k != "messages"} == {
        "model": "openai/gpt-oss-120b", "response_format": {"type": "json_object"}, "temperature": 0.3}
    prompt = request["body"]["messages"][1]["content"]
    marks = [f"Correct diagnosis: {case['correct_diagnosis']}", "student: QUESTION-MARK", "patient: ANSWER-MARK",
             "Stage task: Summary of the history\nStudent's answer: HISTORY-MARK", "Vital signs",
             "Student's answer: EXAM-MARK", "PRELIM-MARK", "(nothing ordered)", f"Stage task: {case['stages']['labs']['question']}",
             "Student's answer: TASK-ANSWER-MARK", "Diagnosis: DIAGNOSIS-MARK", "Treatment plan: PLAN-MARK",
             "Stage task: Non-clinical diagnosis\nStudent's answer: NON-CLINICAL-MARK"]
    positions = [prompt.index(m) for m in marks]
    assert positions == sorted(positions)


@pytest.mark.parametrize("reply", [(503, {"error": "overloaded"}), DROP, "not json", '{"positive_points": []}',
                                   '{"positive_points": "x", "negative_points": []}', "[]", '{"positive_points": [{}], "negative_points": []}'])
def test_work_is_kept_when_the_review_fails(app, student, reply):
    attempt_id = start(app, student)
    good, app.groq.evaluator_reply = app.groq.evaluator_reply, reply
    answer = finish(student, attempt_id)
    assert (answer.status_code, answer.json()["code"]) == (409, "failed")
    assert len(app.groq.evaluator_requests) == 3  # every try is used up without anybody asking
    detail = student.get(f"/api/attempts/{attempt_id}").json()
    assert (detail["status"], detail["evaluation"], detail["diagnosis"]) == ("submitted", None, "DIAGNOSIS-MARK")

    app.groq.evaluator_reply = good
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).json()["code"] == "failed"
    review = student.post(f"/api/attempts/{attempt_id}/review", json={"retry": True})
    assert review.json()["evaluation"]["positive_points"]
    for body in ({}, {"retry": True}):
        assert student.post(f"/api/attempts/{attempt_id}/review", json=body).json() == review.json()
    assert len(app.groq.evaluator_requests) == 4


def test_failed_save_is_not_reported_as_success(app, student):
    attempt_id = start(app, student)
    app.db.fail_updates_of = {"attempts"}
    go_to(student, attempt_id, "final")
    assert advance(student, attempt_id, "anamnesis").status_code == 503
    app.db.fail_updates_of = set()
    assert finish(student, attempt_id).status_code == 200


def test_finished_attempt_cannot_be_changed(app, student):
    attempt_id = start(app, student)
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).status_code == 409
    assert student.get(f"/api/attempts/{attempt_id}").status_code == 404  # nothing to show yet
    finish(student, attempt_id)
    assert advance(student, attempt_id, "final", {"diagnosis": "CHANGED"}).status_code == 200  # closed already
    assert act(student, attempt_id, "answers", stage="final", answers={"diagnosis": "CHANGED"}).status_code == 409
    assert app.db.tables["attempts"][0]["diagnosis"] == "DIAGNOSIS-MARK"
    assert chat(student, attempt_id, q(1)).status_code == order(student, attempt_id).status_code == 409


def test_two_reviews_at_once_ask_the_model_once(app, student):
    attempt_id = start(app, student)
    submit(student, attempt_id)
    with ThreadPoolExecutor(3) as pool:
        codes = [r.status_code for r in pool.map(
            lambda _: student.post(f"/api/attempts/{attempt_id}/review", json={}), range(3))]
    assert codes == [200] * 3 and len(app.groq.evaluator_requests) == 1


@pytest.mark.parametrize("answers", ["text", ["x"], {"summary": 5}, {"summary": "x" * 20_001}, {"diagnosis": "other stage"}])
def test_invalid_answers(app, student, answers):
    attempt_id = start(app, student)
    assert act(student, attempt_id, "answers", stage="anamnesis", answers=answers).status_code == 400
    assert advance(student, attempt_id, "anamnesis", answers).status_code == 400
    assert app.db.tables["attempts"][0]["stage"] == "anamnesis" and app.db.tables["attempts"][0]["answers"] == {}


# ── A page opened before phase 2 ─────────────────────
OLD_ANSWERS = {
    "anamnesis": {"duration_seconds": -5}, "exam": {"duration_seconds": "9"},
    "preliminary_diagnosis": {"duration_seconds": 180, "text": "PRELIM-MARK"},
    "labs": {"duration_seconds": 10**9, "task_answer": "TASK-ANSWER-MARK"},
    "final": {"diagnosis": "DIAGNOSIS-MARK", "treatment_plan": "PLAN-MARK"},
}


def test_an_attempt_open_during_the_release_can_be_finished(app, student):
    """The old page sends no page ID, orders in any stage and saves everything at the end."""
    attempt_id = start(app, student)
    make_old(app, attempt_id)
    path = f"/api/attempts/{attempt_id}"
    assert student.post(f"{path}/orders", json={"stage": "labs", "keys": ["adrenal_ct"]}).json()["results"][0]["available"]
    assert student.post(f"{path}/chat", json={"questions": [q(1)]}).status_code == 200
    for action in ("answers", "advance", "pause", "open"):
        assert act(student, attempt_id, action, stage="final").json()["code"] == "old"
    assert student.post(f"{path}/finish", json=OLD_ANSWERS).json() == {"ok": True}
    assert student.post(f"{path}/finish", json={"final": {"diagnosis": "CHANGED"}}).json() == {"ok": True}
    assert student.post(f"{path}/review", json={}).status_code == 200
    prompt = app.groq.evaluator_requests[0]["body"]["messages"][1]["content"]
    for mark in ("Question 1?", "PRELIM-MARK", "Student's answer: TASK-ANSWER-MARK", "Diagnosis: DIAGNOSIS-MARK"):
        assert mark in prompt
    assert app.db.tables["attempts"][0]["duration_seconds"] == 1500


def test_an_old_page_cannot_start_or_finish_without_the_clock(app, student):
    r = student.post("/api/attempts", json={"case_id": app.case_id(CASE_IDS[0])})
    assert (r.status_code, r.json()["code"]) == (409, "reload")
    attempt_id = start(app, student)
    assert student.post(f"/api/attempts/{attempt_id}/finish", json=OLD_ANSWERS).json()["code"] == "reload"
    assert app.db.tables["attempts"][0]["status"] == "in_progress"


def test_instructors_see_what_the_student_was_shown(app, student, staff):
    case = json.loads((ROOT / f"cases/{CASE_IDS[0]}.json").read_text(encoding="utf-8"))["en"]
    attempt_id = start(app, student)
    path = f"/api/admin/attempts/{attempt_id}"
    given = order(student, attempt_id, "labs", ["adrenal_ct", "electrolytes", "troponin"]).json()["results"]
    assert staff.get(path).json()["shown"] == {}  # not finished yet
    # The finished work, with a description of the image.
    answers = {**ANSWERS["labs"], f"image_{given[0]['images'][0]['id']}": "IMAGE-MARK"}
    advance(student, attempt_id, "labs", answers)
    submit(student, attempt_id)

    # A newer version of the case changes nothing: the attempt keeps its own.
    version = next(v for v in app.db.tables["case_versions"] if v["id"] == app.db.tables["attempts"][0]["case_version_id"])
    newer = json.loads(json.dumps(version)) | {"id": "66666666-6666-4666-8666-666666666666", "number": 2}
    newer["content"]["en"]["labs"] = {}
    version["status"] = "archived"
    app.db.tables["case_versions"].append(newer)

    ct, electrolytes, troponin = staff.get(path).json()["shown"]["labs"]["results"]
    [image] = ct["images"]
    assert staff.get(image["src"]).content == (ROOT / f"images/cases/{CASE_IDS[0]}/ct-adrenal.png").read_bytes()
    assert (ct["rows"], ct["report"]) == ([], case["labs"]["adrenal_ct"]["rows"])
    assert [electrolytes, troponin] == given[1:]
    assert electrolytes["rows"] == case["labs"]["electrolytes"]["rows"] and not troponin["available"]
    # The student still gets neither the report nor the staff addresses.
    own = student.get(f"/api/attempts/{attempt_id}").json()
    assert "shown" not in own and "report" not in json.dumps(given)
    assert student.get(image["src"]).status_code == 401


def test_an_annulled_attempt_does_not_give_away_the_diagnosis(app, student, staff):
    attempt_id = start(app, student)
    assert finish(student, attempt_id).json()["correct_diagnosis"]
    assert staff.post(f"/api/admin/attempts/{attempt_id}/annul", json={"reason": "Fire alarm"}).status_code == 200
    assert student.get(f"/api/attempts/{attempt_id}").json()["correct_diagnosis"] is None


# ── History ──────────────────────────────────────────
def test_history(app, student):
    first, second, unfinished = (start(app, student, slug) for slug in (CASE_IDS[0], CASE_IDS[1], CASE_IDS[2]))
    finish(student, first)
    finish(student, second)
    history = student.get("/api/attempts").json()
    assert [a["id"] for a in history["attempts"]] == [second, first]
    assert set(history["attempts"][0]) == {"id", "case_title", "status", "finished_at", "duration_seconds", "voided_at", "difficulty",
                                             "mode", "published_at", "score", "passed", "exam"}
    assert history["stats"] == {"cases_completed": 2, "total_practice_hours": 0.0}
    [going] = history["unfinished"]
    assert going["id"] == unfinished and not going["paused"] and 1490 < going["total_left"] <= 1500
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
    seen = staff.get(f"/api/admin/attempts/{old['id']}").json()
    assert (seen["case_title"], seen["shown"]) == ("Old case", {})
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
    assert start(app, student) == attempt_id  # unfinished work goes on, with the version it began with
    app.db.tables["attempts"][0]["status"] = "submitted"
    second = start(app, student)
    assert second != attempt_id
    chat(student, second, q(1))
    prompts = [r["body"]["messages"][0]["content"] for r in app.groq.patient_requests]
    assert ["NEW-PERSONA" in p for p in prompts] == [False, True]


def test_catalogue_matches_the_cases():
    from api.cases import LABELS
    for slug in CASE_IDS:
        case = json.loads((ROOT / f"cases/{slug}.json").read_text(encoding="utf-8"))["en"]
        assert set(case["exam"]) <= set(LABELS["exam"]) and set(case["labs"]) <= set(LABELS["labs"])
    assert all(re.fullmatch(r"[a-z0-9_]+", key) for labels in LABELS.values() for key in labels)
