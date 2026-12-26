"""Exams: window, order, attempts allowed, states, publication, who has seen a case before."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ADMIN_B, CASE_IDS, STUDENT_A, STUDENT_B
from rubric_tools import SLUG, grader, rubric, set_rubric, until
from test_attempt_clock import pass_time
from test_attempts import MINUTES, PAGE, act, begin, finish, reopen_ok, submit
from test_editor import V, approve_and_publish, published, rubric_for, save

FORMAT = "%Y-%m-%dT%H:%M"


def clock_time(hours, zone=timezone.utc):
    return (datetime.now(zone) + timedelta(hours=hours)).strftime(FORMAT)


def settings(app, slugs=(CASE_IDS[0],), students=(STUDENT_A,), **changes):
    versions = {v["case_id"]: v["id"] for v in app.db.tables["case_versions"] if v["status"] == "published"}
    return {"title": "Midterm", "instructions": "Read carefully.", "opens_at": clock_time(-1), "closes_at": clock_time(3),
            "timezone": "UTC", "case_order": "fixed", "attempt_limit": 1, "locks_practice": True, "student_ids": list(students),
            "cases": [{"version_id": versions[app.case_id(s)], "difficulty": "advanced"} for s in slugs], **changes}


def create(app, staff, *args, assign=True, **changes):
    r = staff.post("/api/admin/exams", json=settings(app, *args, **changes))
    assert r.status_code == 200, r.text
    if assign:
        r2 = staff.post(f"/api/admin/exams/{r.json()['id']}/assign", json={"revision": 0})
        assert r2.status_code == 200, r2.text
    return r.json()["id"]


def session(app):
    return app.db.tables["exam_sessions"][0]


def move(app, opens=None, closes=None):
    """Moves the window: hours from now."""
    for column, hours in (("opens_at", opens), ("closes_at", closes)):
        if hours is not None:
            session(app)[column] = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def look(client, exam_id):
    return client.get(f"/api/exams/{exam_id}").json()


def begin_next(client, exam_id, page=PAGE, **body):
    upcoming = look(client, exam_id)["next"] or {"run": 1, "number": 1}
    return client.post(f"/api/exams/{exam_id}/start", json={**upcoming, "minutes": MINUTES, "page": page, **body})


def take(client, exam_id):
    """Takes the next case to the end."""
    attempt_id = begin_next(client, exam_id).json()["attempt_id"]
    r = finish(client, attempt_id)
    assert (r.status_code, r.json()["code"]) == (409, "withheld")
    return attempt_id


def row(app, attempt_id):
    return next(a for a in app.db.tables["attempts"] if a["id"] == attempt_id)


def detail(staff, exam_id):
    return staff.get(f"/api/admin/exams/{exam_id}").json()


def participant(staff, exam_id, n=0):
    return detail(staff, exam_id)["participants"][n]


def evaluated(app, *attempt_ids):
    until(lambda: all(row(app, a)["status"] == "completed" for a in attempt_ids))


# ── Taking an exam ───────────────────────────────────
def test_two_cases_from_assignment_to_published_results(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    exam_id = create(app, staff, CASE_IDS[:2])
    [listed] = student.get("/api/exams").json()
    assert (listed["title"], listed["state"], listed["cases"], listed["next"]) == ("Midterm", "not_started", 2, {"run": 1, "number": 1})

    first = begin_next(student, exam_id).json()
    assert first["mode"] == "exam" and first["difficulty"] == "Advanced"
    assert look(student, exam_id)["current"] == first["attempt_id"] and look(student, exam_id)["next"] is None
    assert act(student, first["attempt_id"], "pause").json()["code"] == "no_pause"
    unfinished = student.get("/api/attempts").json()["unfinished"][0]
    assert (unfinished["exam"]["exam_id"], unfinished["exam"]["number"], unfinished["exam"]["of"]) == (exam_id, 1, 2)
    assert finish(student, first["attempt_id"]).json()["code"] == "withheld"
    assert look(student, exam_id)["next"] == {"run": 1, "number": 2} and look(student, exam_id)["state"] == "in_progress"
    second = take(student, exam_id)
    assert row(app, second)["case_version_id"] != row(app, first["attempt_id"])["case_version_id"]
    evaluated(app, first["attempt_id"], second)
    assert (look(student, exam_id)["state"], look(student, exam_id)["next"]) == ("submitted", None)
    assert begin_next(student, exam_id).json()["code"] == "exam_closed"  # one attempt is allowed

    p = participant(staff, exam_id)
    assert p["state"] == "review" and [c["state"] for c in p["runs"][0]["cases"]] == ["review", "review"]
    assert p["runs"][0]["cases"][0]["attempt"]["score"] == 100
    assert staff.post(f"/api/admin/exams/{exam_id}/publish", json={}).json() == {"published": 2}
    assert participant(staff, exam_id)["state"] == "published" == look(student, exam_id)["state"]
    published = student.get(f"/api/attempts/{first['attempt_id']}").json()
    assert published["grade"]["total"] == 100 and published["correct_diagnosis"]
    actions = [a["action"] for a in app.db.tables["audit_log"]]
    assert actions == ["exam_created", "exam_assigned", "exam_results_published"]


def test_nothing_of_the_result_is_seen_before_publication(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    exam_id = create(app, staff)
    attempt_id = take(student, exam_id)
    evaluated(app, attempt_id)
    seen = "".join(student.get(p).text for p in ("/api/attempts", f"/api/attempts/{attempt_id}", "/api/exams", f"/api/exams/{exam_id}"))
    seen += student.post(f"/api/attempts/{attempt_id}/review", json={"retry": True}).text
    case = next(v for v in app.db.tables["case_versions"] if v["id"] == row(app, attempt_id)["case_version_id"])["content"]["en"]
    # The title of the case names the diagnosis.
    for hidden in (case["case_title"], case["correct_diagnosis"], "EXPECTED", "FEEDBACK", '"passed":true', '"score":100'):
        assert hidden not in seen, hidden
    assert student.get("/api/attempts").json()["attempts"][0]["case_title"] == "Midterm, case 1"


def test_a_corrected_result_must_be_published_again(app, student, staff):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    exam_id = create(app, staff)
    attempt_id = take(student, exam_id)
    evaluated(app, attempt_id)
    publish = f"/api/admin/exams/{exam_id}/publish"
    assert staff.post(publish, json={"attempt_ids": [attempt_id]}).json() == {"published": 1}
    assert staff.post(publish, json={"attempt_ids": [attempt_id]}).status_code == 409
    scores = dict.fromkeys(MINUTES, 50)
    assert staff.post(f"/api/admin/attempts/{attempt_id}/grade", json={"number": 0, "scores": scores, "comments": {}, "reason": "r"}).status_code == 200
    assert student.get(f"/api/attempts/{attempt_id}").json()["grade"] is None
    assert participant(staff, exam_id)["state"] == "review"
    staff.post(publish, json={"attempt_ids": [attempt_id]})
    assert student.get(f"/api/attempts/{attempt_id}").json()["grade"]["total"] == 50


def test_the_exam_goes_on_with_one_attempt_whatever_the_browser_does(app, student, staff):
    exam_id = create(app, staff, CASE_IDS[:2])
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda _: student.post(f"/api/exams/{exam_id}/start", json={
            "run": 1, "number": 1, "minutes": MINUTES, "page": PAGE}).json()["attempt_id"], range(6)))
    assert len(set(answers)) == 1 and len(app.db.tables["exam_runs"]) == 1
    # The time runs out while the page is closed: the next case waits until the student starts it.
    pass_time(app, 1600)
    until(lambda: row(app, answers[0])["status"] != "in_progress")
    r = student.post(f"/api/exams/{exam_id}/start", json={"run": 1, "number": 1, "minutes": MINUTES, "page": PAGE})
    assert r.json()["code"] == "exam_moved_on" and len(app.db.tables["attempts"]) == 1
    assert begin_next(student, exam_id).status_code == 200


def test_random_order_is_drawn_once(app, student, staff):
    exam_id = create(app, staff, CASE_IDS, case_order="random")
    begin_next(student, exam_id)
    order = app.db.tables["exam_runs"][0]["case_order"]
    assert sorted(order) == sorted(c["id"] for c in app.db.tables["exam_cases"])
    submit(student, app.db.tables["attempts"][0]["id"])
    begin_next(student, exam_id)
    assert [a["exam_case_id"] for a in app.db.tables["attempts"]] == order[:2]
    from api.exams import new_order
    cases = [{"id": n, "position": n} for n in range(5)]
    assert new_order({"case_order": "fixed"}, cases[::-1]) == [0, 1, 2, 3, 4]
    assert len({tuple(new_order({"case_order": "random"}, cases)) for _ in range(50)}) > 10


# ── The window ───────────────────────────────────────
def test_the_window(app, student, staff):
    exam_id = create(app, staff, CASE_IDS[:2], opens_at=clock_time(1))
    assert look(student, exam_id)["state"] == "assigned" and participant(staff, exam_id)["state"] == "assigned"
    assert begin_next(student, exam_id).json()["code"] == "exam_closed"
    move(app, opens=-1)
    attempt_id = begin_next(student, exam_id).json()["attempt_id"]
    move(app, closes=-0.01)
    assert reopen_ok(student, attempt_id)  # a started case gets its 25 minutes
    assert student.get("/api/attempts").json()["unfinished"][0]["total_left"] > 1400
    submit(student, attempt_id)
    assert look(student, exam_id)["state"] == "incomplete" == participant(staff, exam_id)["state"]
    assert [c["state"] for c in participant(staff, exam_id)["runs"][0]["cases"]][1] == "expired"
    assert begin_next(student, exam_id, run=1, number=2).json()["code"] == "exam_closed"

    more = f"/api/admin/exams/{exam_id}/participants/{STUDENT_A}"
    assert staff.post(more, json={"extra_runs": 0, "extended_until": clock_time(1)}).status_code == 400  # no reason
    assert staff.post(more, json={"extra_runs": 0, "extended_until": clock_time(-1), "reason": "x"}).status_code == 400
    assert staff.post(more, json={"extra_runs": 0, "extended_until": clock_time(1), "reason": "Power cut"}).status_code == 200
    assert begin_next(student, exam_id).status_code == 200
    assert app.db.tables["audit_log"][-1]["details"]["reason"] == "Power cut"


def test_somebody_who_never_came_is_expired_not_failed(app, staff):
    exam_id = create(app, staff)
    move(app, closes=-0.01)
    p = participant(staff, exam_id)
    assert (p["state"], p["runs"]) == ("expired", [])


def test_attempts_allowed(app, student, staff):
    exam_id = create(app, staff, attempt_limit=2)
    take(student, exam_id)
    assert look(student, exam_id)["next"] == {"run": 2, "number": 1}
    take(student, exam_id)
    assert look(student, exam_id)["next"] is None
    staff.post(f"/api/admin/exams/{exam_id}/participants/{STUDENT_A}", json={"extra_runs": 1, "reason": "Fire alarm"})
    take(student, exam_id)
    assert look(student, exam_id)["next"] is None
    assert [r["number"] for r in participant(staff, exam_id)["runs"]] == [1, 2, 3] and len(app.db.tables["attempts"]) == 3


def test_an_annulled_case_can_be_taken_again(app, student, staff):
    exam_id = create(app, staff, CASE_IDS[:2])
    first = begin_next(student, exam_id).json()["attempt_id"]
    assert staff.post(f"/api/admin/attempts/{first}/annul", json={"reason": "The computer broke"}).status_code == 200
    assert look(student, exam_id)["next"] == {"run": 1, "number": 1}
    again = begin_next(student, exam_id).json()["attempt_id"]
    assert row(app, again)["exam_case_id"] == row(app, first)["exam_case_id"]
    case = participant(staff, exam_id)["runs"][0]["cases"][0]
    assert (case["attempt"]["id"], [v["id"] for v in case["voided"]]) == (again, [first])


def test_a_cancelled_exam(app, student, staff):
    exam_id = create(app, staff, CASE_IDS[:2])
    attempt_id = begin_next(student, exam_id).json()["attempt_id"]
    assert staff.post(f"/api/admin/exams/{exam_id}/cancel", json={"revision": 1}).status_code == 200
    assert finish(student, attempt_id).json()["code"] == "withheld"
    assert look(student, exam_id)["cancelled"] and begin_next(student, exam_id).json()["code"] == "exam_closed"
    evaluated(app, attempt_id)
    assert staff.post(f"/api/admin/exams/{exam_id}/publish", json={}).json() == {"published": 1}

    draft = create(app, staff, assign=False)
    assert staff.post(f"/api/admin/exams/{draft}/cancel", json={"revision": 0}).status_code == 200
    assert staff.get(f"/api/admin/exams/{draft}").status_code == 404


# ── Preparing an exam ────────────────────────────────
def test_a_draft_does_not_exist_for_students(app, student, staff):
    exam_id = create(app, staff, assign=False)
    assert student.get("/api/exams").json() == [] and student.get(f"/api/exams/{exam_id}").status_code == 404
    assert staff.post(f"/api/admin/exams/{exam_id}/publish", json={}).status_code == 409


def test_the_version_and_level_are_pinned(app, student, staff):
    exam_id = create(app, staff)
    version = next(v for v in app.db.tables["case_versions"] if v["id"] == app.db.tables["exam_cases"][0]["case_version_id"])
    version["status"] = "archived"
    assert detail(staff, exam_id)["cases"][0]["archived"]
    kept = settings(app, slugs=(), cases=[{"version_id": version["id"], "difficulty": "advanced"}], revision=1, title="Renamed")
    assert staff.put(f"/api/admin/exams/{exam_id}", json=kept).status_code == 200  # it stays in this exam
    assert staff.post("/api/admin/exams", json=kept).status_code == 400  # but not in a new one
    r = begin_next(student, exam_id, difficulty="easy")  # what a page sends does not count
    assert r.json()["difficulty"] == "Advanced" and row(app, r.json()["attempt_id"])["case_version_id"] == version["id"]


def test_changes_after_somebody_has_begun(app, student, staff):
    exam_id = create(app, staff, CASE_IDS[:2])
    stored = detail(staff, exam_id)
    whole = settings(app, CASE_IDS[:2], opens_at=stored["opens_at"], closes_at=stored["closes_at"], revision=1)
    begin_next(student, exam_id)
    url = f"/api/admin/exams/{exam_id}"
    for change in (settings(app, CASE_IDS[:1])["cases"], whole["cases"][::-1]):
        assert staff.put(url, json={**whole, "cases": change}).status_code == 409
    for change in ({"attempt_limit": 2}, {"case_order": "random"}, {"opens_at": clock_time(-2)}, {"student_ids": []}):
        assert staff.put(url, json={**whole, **change}).status_code in (400, 409), change
    assert staff.put(url, json={**whole, "title": "New title", "closes_at": clock_time(5)}).status_code == 200
    assert look(student, exam_id)["title"] == "New title"
    assert staff.put(url, json=whole).status_code == 409  # an old revision


@pytest.mark.parametrize("change", [
    {"title": " "}, {"timezone": "Mars/Base"}, {"timezone": None}, {"opens_at": "soon"}, {"closes_at": None}, {"closes_at": clock_time(-3)},
    {"attempt_limit": 0}, {"attempt_limit": 1.5}, {"attempt_limit": True}, {"case_order": "x"}, {"locks_practice": "yes"}, {"cases": "x"},
    {"cases": [{"version_id": STUDENT_A, "difficulty": "easy"}]}, {"student_ids": None}, {"student_ids": ["x"]}, {"title": "x" * 201}])
def test_invalid_exams(app, staff, change):
    assert staff.post("/api/admin/exams", json={**settings(app), **change}).status_code == 400
    assert app.db.tables["exam_sessions"] == [] and app.db.tables["audit_log"] == []


def test_a_case_level_and_repeats_are_checked(app, staff):
    body = settings(app)
    for wrong in ([{**body["cases"][0], "difficulty": "hard"}], body["cases"] * 2):
        assert staff.post("/api/admin/exams", json={**body, "cases": wrong}).status_code == 400
    empty = create(app, staff, (), assign=False)
    assert staff.post(f"/api/admin/exams/{empty}/assign", json={"revision": 0}).status_code == 400


def test_times_are_those_of_the_time_zone(app, staff, student):
    exam_id = create(app, staff, opens_at="2027-02-12T10:00", closes_at="2027-02-12T13:00", timezone="Asia/Tashkent")
    assert session(app)["opens_at"].startswith("2027-02-12T05:00:00")
    assert detail(staff, exam_id)["opens_at"] == "2027-02-12T10:00" and look(student, exam_id)["timezone"] == "Asia/Tashkent"
    skipped = settings(app, opens_at="2027-03-28T02:30", closes_at="2027-03-28T09:00", timezone="Europe/Berlin")
    assert "does not exist" in staff.post("/api/admin/exams", json=skipped).json()["detail"]


def test_list_of_exams(app, staff, student):
    begun = create(app, staff, CASE_IDS[:2], title="Begun")
    begin_next(student, begun)
    draft = create(app, staff, CASE_IDS[:1], (STUDENT_A,), title="Draft", assign=False)
    listed = {e["id"]: e for e in staff.get("/api/admin/exams").json()}
    assert {i: (e["title"], e["status"], e["cases"], e["participants"], e["begun"]) for i, e in listed.items()} == {
        begun: ("Begun", "assigned", 2, 1, 1), draft: ("Draft", "draft", 1, 1, 0)}


# ── Other organisations and other students ───────────
def test_exams_of_others(app, student, other_student, staff, sign_in):
    exam_id, stranger = create(app, staff), sign_in(admin_id=ADMIN_B)
    assert staff.post("/api/admin/exams", json=settings(app, students=(STUDENT_A, STUDENT_B))).status_code == 404
    assert stranger.get("/api/admin/exams").json() == [] and stranger.get(f"/api/admin/exams/{exam_id}").status_code == 404
    body = {**settings(app), "revision": 1, "extra_runs": 1, "reason": "x"}
    assert stranger.put(f"/api/admin/exams/{exam_id}", json=body).status_code == 404
    for step in ("assign", "cancel", "publish", f"participants/{STUDENT_A}"):
        assert stranger.post(f"/api/admin/exams/{exam_id}/{step}", json=body).status_code == 404
    assert other_student.get("/api/exams").json() == [] and begin_next_raw(other_student, exam_id).status_code == 404
    attempt_id = begin_next(student, exam_id).json()["attempt_id"]
    assert other_student.get(f"/api/attempts/{attempt_id}").status_code == 404


def begin_next_raw(client, exam_id):
    return client.post(f"/api/exams/{exam_id}/start", json={"run": 1, "number": 1, "minutes": MINUTES, "page": PAGE})


# ── Seen before, and practice during the exam ────────
def test_the_instructor_is_warned_who_knows_the_case(app, student, staff):
    finish(student, begin(app, student, difficulty="easy").json()["attempt_id"])
    exam_id = create(app, staff, CASE_IDS[:2], assign=False)
    [seen] = detail(staff, exam_id)["seen_before"]
    assert (seen["student_id"], seen["attempts"], seen["saw_answers"], seen["last"]["mode"], seen["last"]["difficulty"]) == (
        STUDENT_A, 1, True, "practice", "easy")
    r = staff.post(f"/api/admin/exams/{exam_id}/assign", json={"revision": 0})
    assert (r.status_code, r.json()["code"]) == (409, "seen_before") and session(app)["status"] == "draft"
    # One more attempt since the warning: the instructor must look again.
    begin(app, student)
    late = staff.post(f"/api/admin/exams/{exam_id}/assign", json={"revision": 0, "seen_confirmed": r.json()["confirm"]})
    assert late.json()["code"] == "seen_before"
    assert staff.post(f"/api/admin/exams/{exam_id}/assign", json={"revision": 0, "seen_confirmed": late.json()["confirm"]}).status_code == 200


def test_adding_a_student_who_knows_the_case(app, student, staff):
    [new] = staff.post("/api/admin/students/create", json={"count": 1}).json()["students"]
    new_id = next(s["id"] for s in app.db.tables["students"] if s["login"] == new)
    exam_id = create(app, staff, students=(new_id,))
    begin(app, student)
    body = {**settings(app, students=(new_id, STUDENT_A)), "revision": 1}
    r = staff.put(f"/api/admin/exams/{exam_id}", json=body)
    assert r.json()["code"] == "seen_before"
    assert staff.put(f"/api/admin/exams/{exam_id}", json={**body, "seen_confirmed": r.json()["confirm"]}).status_code == 200


def test_practice_of_the_same_case_is_closed_during_the_exam(app, student, staff):
    done = begin(app, student).json()["attempt_id"]
    assert finish(student, done).status_code == 200
    paused = begin(app, student).json()["attempt_id"]
    act(student, paused, "pause")
    exam_id = create(app, staff, assign=False)
    confirm = staff.post(f"/api/admin/exams/{exam_id}/assign", json={"revision": 0}).json()["confirm"]
    staff.post(f"/api/admin/exams/{exam_id}/assign", json={"revision": 0, "seen_confirmed": confirm})

    case_id = app.case_id(CASE_IDS[0])
    assert case_id not in {c["id"] for c in student.get("/api/cases").json()} and begin(app, student).status_code == 404
    for r in (student.get(f"/api/attempts/{done}"), student.post(f"/api/attempts/{done}/review", json={}), act(student, paused, "open"),
              act(student, paused, "resume")):
        assert (r.status_code, r.json()["code"]) == (409, "exam_open")
    attempt_id = begin_next(student, exam_id).json()["attempt_id"]  # the paused practice does not stop the exam
    move(app, closes=-0.01)
    assert case_id not in {c["id"] for c in student.get("/api/cases").json()}  # still working on it
    submit(student, attempt_id)
    assert case_id in {c["id"] for c in student.get("/api/cases").json()}
    assert student.get(f"/api/attempts/{done}").status_code == 200 and reopen_ok(student, paused)


def assign_confirmed(staff, exam_id):
    """Assigns after the warning that somebody knows the cases."""
    url = f"/api/admin/exams/{exam_id}/assign"
    warned = staff.post(url, json={"revision": 0}).json()
    assert warned["code"] == "seen_before"
    assert staff.post(url, json={"revision": 0, "seen_confirmed": warned["confirm"]}).status_code == 200


def test_the_result_of_an_earlier_exam_is_closed_during_a_retake(app, student, staff):
    first = create(app, staff)
    earlier = take(student, first)
    evaluated(app, earlier)
    staff.post(f"/api/admin/exams/{first}/publish", json={})
    second = create(app, staff, assign=False)
    assign_confirmed(staff, second)
    for r in (student.get(f"/api/attempts/{earlier}"), student.post(f"/api/attempts/{earlier}/review", json={})):
        assert (r.status_code, r.json()["code"]) == (409, "exam_open")
        assert "evaluation" not in r.json()
    retake = take(student, second)
    evaluated(app, retake)
    assert student.get(f"/api/attempts/{retake}").json()["evaluation"] is None  # not published: says so, as always
    app.db.tables["exam_sessions"][1]["closes_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert student.get(f"/api/attempts/{earlier}").json()["evaluation"]


def test_two_open_exams_with_the_same_case_do_not_stop_each_other(app, student, staff):
    exams = [create(app, staff), create(app, staff)]
    attempts = [begin_next(student, e).json()["attempt_id"] for e in exams]
    assert all(reopen_ok(student, a) for a in attempts)


def test_a_result_published_early_is_closed_again_when_annulled(app, student, staff):
    exam_id = create(app, staff)
    attempt_id = take(student, exam_id)
    evaluated(app, attempt_id)
    staff.post(f"/api/admin/exams/{exam_id}/publish", json={"early": True})
    assert student.get(f"/api/attempts/{attempt_id}").json()["evaluation"]  # the instructor confirmed that
    staff.post(f"/api/admin/attempts/{attempt_id}/annul", json={"reason": "Wrong room"})
    assert look(student, exam_id)["next"]  # the case can be taken again
    assert student.get(f"/api/attempts/{attempt_id}").json()["code"] == "exam_open"
    move(app, closes=-0.01)
    assert student.get(f"/api/attempts/{attempt_id}").status_code == 200


@pytest.mark.parametrize("on_copy", [True, False])
def test_a_copy_of_a_case_counts_as_the_same_case(app, student, staff, on_copy):
    """An instructor copies a shared case to give it a rubric. The original shows the same answers, and the other way round."""
    copies = [published(app)]
    for _ in range(2):  # a copy, and a copy of the copy
        made = staff.post(f"{V}/{copies[-1]['id']}/copy", json={}).json()["id"]
        draft = staff.get(f"{V}/{made}").json()
        approve_and_publish(staff, save(staff, draft, rubric=rubric_for(draft)).json())
        copies.append(next(v for v in app.db.tables["case_versions"] if v["id"] == made))
    original, last = copies[0], copies[-1]
    examined, practised = (last, original) if on_copy else (original, last)
    slug = next(c["slug"] for c in app.db.tables["cases"] if c["id"] == practised["case_id"])
    done = begin(app, student, slug).json()["attempt_id"]
    assert row(app, done)["case_version_id"] == practised["id"]
    finish(student, done)
    exam_id = create(app, staff, (), assign=False, cases=[{"version_id": examined["id"], "difficulty": "advanced"}])
    [seen] = detail(staff, exam_id)["seen_before"]
    assert (seen["case_id"], seen["attempts"]) == (examined["case_id"], 1)
    assign_confirmed(staff, exam_id)
    family = {v["case_id"] for v in copies}
    listed = {c["id"] for c in student.get("/api/cases").json()}
    assert not family & listed and len(listed) == 4  # the other cases stay open
    assert student.get(f"/api/attempts/{done}").json()["code"] == "exam_open"
    move(app, closes=-0.01)
    assert family <= {c["id"] for c in student.get("/api/cases").json()}


def test_practice_can_stay_open(app, student, staff):
    create(app, staff, locks_practice=False)
    assert begin(app, student).status_code == 200


# ── Publication ──────────────────────────────────────
def test_publishing_while_others_can_still_start(app, student, staff):
    staff.post("/api/admin/students/create", json={"count": 1})
    exam_id = create(app, staff, students=[s["id"] for s in app.db.tables["students"] if s["id"] != STUDENT_B])
    attempt_id = take(student, exam_id)
    evaluated(app, attempt_id)
    publish = f"/api/admin/exams/{exam_id}/publish"
    assert staff.post(publish, json={}).json()["code"] == "early"
    assert staff.post(publish, json={"attempt_ids": [STUDENT_A], "early": True}).status_code == 409
    assert staff.post(publish, json={"early": True}).json() == {"published": 1}


def test_states_of_the_evaluation(app, student, staff):
    app.groq.evaluator_reply = (500, {})
    exam_id = create(app, staff)
    attempt_id = take(student, exam_id)
    until(lambda: participant(staff, exam_id)["state"] == "failed")
    assert look(student, exam_id)["state"] == "submitted"
    assert staff.post(f"/api/admin/exams/{exam_id}/publish", json={}).status_code == 409
    from fakes import DEFAULT_EVALUATION
    import json
    app.groq.evaluator_reply = json.dumps(DEFAULT_EVALUATION)
    staff.post(f"/api/admin/attempts/{attempt_id}/review-again", json={})
    evaluated(app, attempt_id)
    assert participant(staff, exam_id)["state"] == "review"
