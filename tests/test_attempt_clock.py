"""The server clock, stages, autosave and annulment, over HTTP against local fakes.

Nobody waits 25 minutes: `pass_time` moves the start of the clock back in the database.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from conftest import ADMIN_A, ADMIN_B, CASE_IDS, ORG_A
from fakes import DROP
from test_attempts import (ANSWERS, MINUTES, PAGE, act, advance, begin, chat, finish, go_to, make_old, order, q, start,
                           submit)

OTHER_PAGE = "88888888-8888-4888-8888-888888888888"
STAGES = list(MINUTES)


def pass_time(app, seconds):
    for a in app.db.tables["attempts"]:
        for column in ("clock_started_at", "expires_at"):
            if a[column]:
                a[column] = (datetime.fromisoformat(a[column]) - timedelta(seconds=seconds)).isoformat()


def saved(app):
    return app.db.tables["attempts"][0]


def reopen(client, attempt_id, page=PAGE):
    return act(client, attempt_id, "open", page).json()


def near(value, expected):
    """The tests themselves take a moment."""
    return expected - 2 < value <= expected + 0.01


# ── The split of 25 minutes ──────────────────────────
@pytest.mark.parametrize("minutes", [
    None, [], "25", {}, {**MINUTES, "final": 7}, {**MINUTES, "final": 9}, {**MINUTES, "exam": 0, "final": 11},
    {**MINUTES, "exam": -1, "final": 12}, {**MINUTES, "exam": 2.5, "final": 8.5}, {**MINUTES, "exam": "3"},
    {**MINUTES, "exam": True, "final": 10}, {**MINUTES, "extra": 0}])
def test_the_split_must_be_exactly_25_minutes(app, student, minutes):
    assert begin(app, student, minutes=minutes).status_code == 400
    assert app.db.tables["attempts"] == []


def test_start(app, student):
    intro = student.get(f"/api/cases/{app.case_id(CASE_IDS[0])}").json()
    assert intro["minutes"] == MINUTES and intro["unfinished"] is None
    opened = begin(app, student, minutes={**MINUTES, "anamnesis": 1, "final": 12}).json()
    assert opened["allocation"] == {"anamnesis": 60, "exam": 180, "preliminary_diagnosis": 180, "labs": 360, "final": 720}
    assert (opened["clock"]["status"], opened["clock"]["stage"], opened["clock"]["paused"]) == ("in_progress", "anamnesis", False)
    assert near(opened["clock"]["stage_left"], 60) and near(opened["clock"]["total_left"], 1500)
    assert opened["history_reminder"] == (
        "Please ensure you’ve got all non-clinical information before you move further, "
        "as you will need it for a non-clinical diagnosis.")
    assert all(opened["tasks"][stage] for stage in STAGES)


def test_starting_twice_goes_on_with_the_same_attempt(app, student):
    with ThreadPoolExecutor(4) as pool:
        opened = [r.json() for r in pool.map(lambda _: begin(app, student), range(4))]
    assert len({o["attempt_id"] for o in opened}) == len(app.db.tables["attempts"]) == 1
    pass_time(app, 100)
    again = begin(app, student, minutes={**MINUTES, "anamnesis": 7, "final": 6}).json()
    assert again["allocation"]["anamnesis"] == 300 and near(again["clock"]["stage_left"], 200)
    assert student.get(f"/api/cases/{app.case_id(CASE_IDS[0])}").json()["unfinished"] == again["attempt_id"]
    assert start(app, student, CASE_IDS[1]) != again["attempt_id"]


# ── Time ─────────────────────────────────────────────
def test_saved_time_moves_to_the_next_stage(app, student):
    attempt_id = start(app, student)
    pass_time(app, 180)
    clock = advance(student, attempt_id, "anamnesis").json()["clock"]
    assert clock["stage"] == "exam" and near(clock["stage_left"], 300) and near(clock["total_left"], 1320)
    go_to(student, attempt_id, "final")
    clock = reopen(student, attempt_id)["clock"]
    assert near(clock["stage_left"], 1320) and near(clock["total_left"], 1320)


def test_time_runs_out(app, student):
    attempt_id = start(app, student)
    act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "Half a sent"})
    pass_time(app, 310)
    opened = reopen(student, attempt_id)
    assert opened["clock"]["stage"] == "exam" and near(opened["clock"]["stage_left"], 170)
    assert opened["answers"]["anamnesis"] == {"summary": "Half a sent"}
    assert opened["stage_log"] == {"anamnesis": {"seconds": 300, "ended": "timeout", "missing": []}}


def test_several_stages_run_out_while_the_student_is_away(app, student):
    attempt_id = start(app, student)
    pass_time(app, 700)
    r = act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "Too late"})
    assert (r.status_code, r.json()["code"]) == (409, "stage")
    opened = reopen(student, attempt_id)
    assert opened["clock"]["stage"] == "labs" and near(opened["clock"]["stage_left"], 320)
    assert near(opened["clock"]["total_left"], 800) and opened["answers"] == {}
    assert {s: (log["seconds"], log["ended"], log["missing"]) for s, log in opened["stage_log"].items()} == {
        "anamnesis": (300, "timeout", ["summary"]), "exam": (180, "timeout", ["summary"]),
        "preliminary_diagnosis": (180, "timeout", ["text"])}


def test_last_answers_are_accepted_a_moment_after_the_time(app, student):
    """They were sent in time but the network is slow. The next stage gains nothing from it."""
    attempt_id = start(app, student)
    pass_time(app, 302)
    assert chat(student, attempt_id, q(1)).json()["code"] == "stage"  # only answers, no new questions
    assert act(student, attempt_id, "pause").json()["code"] == "stage"
    opened = advance(student, attempt_id, "anamnesis", {"summary": "Unfinished"}).json()
    assert opened["clock"]["stage"] == "exam" and near(opened["clock"]["stage_left"], 178)
    assert opened["answers"]["anamnesis"] == {"summary": "Unfinished"}
    assert opened["stage_log"]["anamnesis"] == {"seconds": 300, "ended": "timeout", "missing": []}


def test_the_whole_time_runs_out(app, student, staff):
    attempt_id = start(app, student)
    go_to(student, attempt_id, "labs")
    act(student, attempt_id, "answers", stage="labs", answers={"task_answer": "Partial"})
    started = datetime.fromisoformat(saved(app)["started_at"])
    pass_time(app, 5000)
    assert reopen(student, attempt_id)["clock"] == {"status": "submitted"}
    work = student.get(f"/api/attempts/{attempt_id}").json()
    assert work["duration_seconds"] == 1500 and work["blocks"]["labs"]["task_answer"] == "Partial"
    assert (work["blocks"]["labs"]["ended"], work["blocks"]["labs"]["missing"]) == ("timeout", [])
    assert work["blocks"]["final"]["missing"] == ["diagnosis", "non_clinical_diagnosis", "treatment_plan"]
    # Finished when the time ran out, not when somebody looked.
    assert abs((datetime.fromisoformat(work["finished_at"]) - started).total_seconds() + 5000 - 1500) < 5
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).status_code == 200
    assert "Diagnosis: (not specified)" in app.groq.evaluator_requests[0]["body"]["messages"][1]["content"]


def test_work_of_a_student_who_never_returned_is_submitted(app, student):
    attempt_id = start(app, student)
    act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "Then the battery died"})
    pass_time(app, 1510)
    for _ in range(50):
        if saved(app)["status"] == "submitted":
            break
        time.sleep(0.1)
    assert saved(app)["blocks"]["anamnesis"]["summary"] == "Then the battery died"
    assert student.get("/api/attempts").json()["attempts"][0]["id"] == attempt_id


# ── Required answers ─────────────────────────────────
@pytest.mark.parametrize("empty", [None, "", " \n\t ", "...", "\u200b"])
@pytest.mark.parametrize("stage", STAGES)
def test_a_stage_cannot_be_left_with_an_empty_answer(app, student, stage, empty):
    attempt_id = start(app, student)
    go_to(student, attempt_id, stage)
    for task in ANSWERS[stage]:
        r = advance(student, attempt_id, stage, {**ANSWERS[stage], task: empty})
        assert (r.status_code, r.json()["code"], r.json()["missing"]) == (422, "missing", [task])
    assert saved(app)["stage"] == stage
    assert advance(student, attempt_id, stage).status_code == 200
    assert saved(app)["stage"] != stage


def test_stages_cannot_be_skipped_or_reopened(app, student):
    attempt_id = start(app, student)
    assert advance(student, attempt_id, "final").json()["clock"]["stage"] == "anamnesis"
    assert act(student, attempt_id, "orders", stage="labs", keys=["adrenal_ct"]).json()["code"] == "stage"
    assert act(student, attempt_id, "advance", stage="nonsense").status_code == 400
    advance(student, attempt_id, "anamnesis")
    assert act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "CHANGED"}).status_code == 409
    assert advance(student, attempt_id, "anamnesis", {"summary": "CHANGED"}).json()["clock"]["stage"] == "exam"
    assert chat(student, attempt_id, q(1)).status_code == 409
    assert saved(app)["answers"] == {"anamnesis": ANSWERS["anamnesis"]} and app.groq.patient_requests == []


def test_next_pressed_many_times_moves_on_once(app, student):
    attempt_id = start(app, student)
    with ThreadPoolExecutor(5) as pool:
        stages = [r.json()["clock"]["stage"] for r in pool.map(lambda _: advance(student, attempt_id, "anamnesis"), range(5))]
    assert stages == ["exam"] * 5 and list(saved(app)["stage_log"]) == ["anamnesis"]


# ── Saving and coming back ───────────────────────────
def test_everything_is_there_after_a_reload(app, student):
    attempt_id = start(app, student)
    app.groq.patient_replies = ["It hurts"]
    chat(student, attempt_id, q(1))
    order(student, attempt_id, "exam", ["vitals", "gcs"])
    act(student, attempt_id, "answers", stage="exam", answers={"summary": "Draft"})
    pass_time(app, 60)
    opened = reopen(student, attempt_id, OTHER_PAGE)
    assert opened["turns"] == [{"id": q(1)["id"], "role": "student", "text": "Question 1?"},
                               {"id": None, "role": "patient", "text": "It hurts"}]
    assert [(r["key"], r["available"]) for r in opened["results"]["exam"]] == [("vitals", True), ("gcs", False)]
    assert opened["answers"] == {"anamnesis": ANSWERS["anamnesis"], "exam": {"summary": "Draft"}}
    assert opened["clock"]["stage"] == "exam" and near(opened["clock"]["total_left"], 1440)


def test_only_the_last_opened_page_can_change_the_attempt(app, student):
    attempt_id = start(app, student)
    reopen(student, attempt_id, OTHER_PAGE)
    for r in (act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "OLD TAB"}),
              advance(student, attempt_id, "anamnesis"), chat(student, attempt_id, q(1)),
              act(student, attempt_id, "pause")):
        assert (r.status_code, r.json()["code"]) == (409, "elsewhere")
    assert saved(app)["answers"] == {}
    assert act(student, attempt_id, "answers", OTHER_PAGE, stage="anamnesis", answers={"summary": "x"}).status_code == 200


def test_answers_are_saved_while_the_patient_is_thinking(app, student, connect):
    import threading
    attempt_id = start(app, student)
    release = threading.Event()
    original = app.groq.handle
    app.groq.handle = lambda *args: (release.wait(5), original(*args))[1]
    try:
        with ThreadPoolExecutor(1) as pool:
            answer = pool.submit(chat, student, attempt_id, q(1))
            time.sleep(0.3)
            began = time.monotonic()
            assert advance(student, attempt_id, "anamnesis").json()["clock"]["stage"] == "exam"
            assert time.monotonic() - began < 2 and not answer.done()
            release.set()
            assert answer.result().status_code == 200
    finally:
        app.groq.handle = original
    submit(student, attempt_id)
    assert [t["role"] for t in saved(app)["blocks"]["anamnesis"]["transcript"]] == ["patient", "student", "patient"]


def test_a_failed_save_changes_nothing(app, student):
    attempt_id = start(app, student)
    app.db.fail_updates_of = {"attempts"}
    assert act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "x"}).status_code == 503
    assert advance(student, attempt_id, "anamnesis").status_code == 503
    app.db.fail_updates_of = set()
    assert (saved(app)["stage"], saved(app)["answers"]) == ("anamnesis", {})
    assert advance(student, attempt_id, "anamnesis").json()["clock"]["stage"] == "exam"


def test_a_change_by_another_server_process_is_not_overwritten(app, student):
    """During a release two processes run at once, each with its own locks."""
    attempt_id = start(app, student)
    original = app.db.handle

    def interfere(method, path, headers, raw):
        if method == "PATCH" and "/attempts" in path:
            saved(app)["revision"] += 1
        return original(method, path, headers, raw)
    app.db.handle = interfere
    try:
        r = advance(student, attempt_id, "anamnesis")
    finally:
        app.db.handle = original
    assert (r.status_code, r.json()["code"], saved(app)["stage"]) == (409, "changed", "anamnesis")


# ── Pause ────────────────────────────────────────────
def test_pause_stops_only_the_clock(app, student):
    attempt_id = start(app, student)
    pass_time(app, 100)
    clock = act(student, attempt_id, "pause", stage="anamnesis", answers={"summary": "Before the break"}).json()["clock"]
    assert clock["paused"] and near(clock["stage_left"], 200)
    assert act(student, attempt_id, "pause").json()["clock"]["stage_left"] == clock["stage_left"]
    pass_time(app, 100_000)
    for r in (act(student, attempt_id, "answers", stage="anamnesis", answers={"summary": "During"}),
              advance(student, attempt_id, "anamnesis"), chat(student, attempt_id, q(1))):
        assert (r.status_code, r.json()["code"]) == (409, "paused")
    opened = reopen(student, attempt_id)
    assert opened["clock"] == clock and opened["answers"]["anamnesis"]["summary"] == "Before the break"
    assert student.get("/api/attempts").json()["unfinished"][0]["paused"] is True

    clock = act(student, attempt_id, "resume").json()["clock"]
    assert not clock["paused"] and near(clock["stage_left"], 200)
    act(student, attempt_id, "resume")
    submit(student, attempt_id)
    assert 100 <= saved(app)["duration_seconds"] <= 103


def test_an_exam_cannot_be_paused(app, student):
    attempt_id = start(app, student)
    saved(app)["mode"] = "exam"
    r = act(student, attempt_id, "pause")
    assert (r.status_code, r.json()["code"]) == (409, "no_pause")
    pass_time(app, 100)
    assert near(reopen(student, attempt_id)["clock"]["total_left"], 1400)


# ── Annulment ────────────────────────────────────────
def test_annulled_work_is_kept_but_does_not_count(app, student, staff, sign_in):
    attempt_id = start(app, student)
    finish(student, attempt_id)
    before = student.get(f"/api/attempts/{attempt_id}").json()
    path = f"/api/admin/attempts/{attempt_id}/annul"
    assert staff.post(path, json={"reason": " "}).status_code == 400
    assert sign_in(admin_id=ADMIN_B).post(path, json={"reason": "x"}).status_code == 404
    assert staff.post(path, json={"reason": "Power cut"}).status_code == 200
    assert staff.post(path, json={"reason": "Again"}).status_code == 200
    after = student.get(f"/api/attempts/{attempt_id}").json()
    assert after.pop("voided_at") and after.pop("void_reason") == "Power cut"
    assert after.pop("correct_diagnosis") is None  # the student may take the case again
    assert after == {k: v for k, v in before.items() if k not in ("voided_at", "void_reason", "correct_diagnosis")}
    assert student.get("/api/attempts").json()["stats"]["cases_completed"] == 0
    assert staff.get("/api/admin/students").json()[0]["cases_completed"] == 0
    [entry] = app.db.tables["audit_log"]
    assert (entry["admin_id"], entry["organization_id"], entry["action"], entry["details"]) == (
        ADMIN_A, ORG_A, "attempt_annulled", {"attempt": attempt_id, "reason": "Power cut"})


def test_annulling_unfinished_work_lets_the_student_start_again(app, student, staff):
    attempt_id = start(app, student)
    advance(student, attempt_id, "anamnesis")
    [row] = staff.get(f"/api/admin/students/{saved(app)['student_id']}/attempts").json()
    assert (row["id"], row["status"]) == (attempt_id, "in_progress")
    act(student, attempt_id, "pause")
    assert staff.post(f"/api/admin/attempts/{attempt_id}/annul", json={"reason": "Fire alarm"}).status_code == 200
    blocks = student.get(f"/api/attempts/{attempt_id}").json()["blocks"]
    assert [blocks[s]["ended"] for s in STAGES] == ["completed"] + ["annulled"] * 4
    assert blocks["anamnesis"]["summary"] == "HISTORY-MARK"
    assert student.post(f"/api/attempts/{attempt_id}/review", json={}).status_code == 409
    assert app.groq.evaluator_requests == []
    assert start(app, student) != attempt_id


def test_old_unfinished_attempts_are_left_alone(app, student, staff):
    attempt_id = start(app, student)
    make_old(app, attempt_id)
    assert staff.get(f"/api/admin/students/{saved(app)['student_id']}/attempts").json() == []
    assert staff.post(f"/api/admin/attempts/{attempt_id}/annul", json={"reason": "x"}).status_code == 409
    assert student.get("/api/attempts").json()["unfinished"] == []
    assert start(app, student) != attempt_id


def test_lost_patient_answer_can_be_asked_for_again(app, student):
    attempt_id = start(app, student)
    app.groq.patient_replies = [DROP, "Yes"]
    assert chat(student, attempt_id, q(1)).status_code == 502
    assert [t["role"] for t in reopen(student, attempt_id)["turns"]] == ["student"]
    assert chat(student, attempt_id, q(1)).json()["turns"][-1]["text"] == "Yes"
