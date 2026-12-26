"""Analytics and files, against attempts whose figures are worked out by hand in the comments."""
import csv
import io
import re
import uuid
from datetime import datetime

import openpyxl
import pytest

from api.cases import STAGES
from conftest import ADMIN_A, ADMIN_B, CASE_IDS, ORG_A, ORG_B, STUDENT_A, STUDENT_B, SUPER_ADMIN
from rubric_tools import SLUG, grader, rubric, set_rubric, until
from test_attempts import begin, finish, start
from test_exams import create, evaluated, take

BASE = "/api/admin/analytics"
WEIGHTS = dict(zip(STAGES, (20, 10, 15, 25, 30)))


def uid(n):
    return f"99999999-9999-4999-8999-{n:012d}"


def version_of(app, slug):
    return next(v["id"] for v in app.db.tables["case_versions"] if v["case_id"] == app.case_id(slug) and v["status"] == "published")


def add(app, n, student, day, score=None, slug=CASE_IDS[0], timeout=(), missing=(), critical=False, missed=(), **changes):
    """An attempt as the server leaves it. Every stage has the score `score`; `missing` and `timeout` name stages."""
    evaluation = None if score is None else {
        "kind": "rubric", "scores": {s: score for s in STAGES}, "total": score, "passed": score >= 60, "weights": WEIGHTS, "passing_threshold": 60,
        "criteria": [{"id": f"c_{s}", "stage": s, "expected": f"EXPECTED {s}", "critical": critical and s == "final", "points": 1, "max_points": 2,
                      "result": "not_met" if s in missed or critical and s == "final" else "met", "rationale": "WHY", "evidence": []} for s in STAGES]}
    row = {
        "id": uid(n), "student_id": student, "organization_id": ORG_A, "case_title": f"Title of {slug}", "case_version_id": version_of(app, slug),
        "difficulty": "advanced", "difficulty_version": 1, "status": "completed" if evaluation else "submitted", "score": score,
        "passed": evaluation and evaluation["passed"], "evaluation": evaluation, "started_at": f"2027-02-{day:02d}T10:00:00+00:00",
        "finished_at": f"2027-02-{day:02d}T10:10:00+00:00", "duration_seconds": 600, "allocation": {s: 300 for s in STAGES},
        "stage_log": {s: {"seconds": 300 if s in timeout else 100, "ended": "timeout" if s in timeout else "completed",
                          "missing": ["summary"] if s in missing else []} for s in STAGES},
        "blocks": {s: {"tasks": [{"id": "summary", "label": f"Conclusion {s}"}], "summary": "SECRET-ANSWER"} for s in STAGES}, **changes}
    app.db._insert("attempts", row)
    if row["status"] == "submitted":
        app.db._insert("grading_jobs", {"attempt_id": uid(n), "state": changes.get("job", "pending")})
    return uid(n)


@pytest.fixture
def lesson(app):
    """Five students of organisation A in two groups, one of whom has not begun."""
    students = [STUDENT_A, *(uid(100 + n) for n in range(2, 6))]
    for n, s in enumerate(students[1:], 2):
        app.db._insert("students", {"id": s, "organization_id": ORG_A, "login": f"STU-91{n}", "is_active": True})
    s1, s2, s3, s4, s5 = students
    for n, (name, members) in enumerate((("Group 1", (s1, s2)), ("Group 2", (s2, s3)))):
        app.db._insert("groups", {"id": uid(200 + n), "organization_id": ORG_A, "name": name})
        app.db._insert("group_members", [{"group_id": uid(200 + n), "student_id": s} for s in members])
    add(app, 1, s1, 1, 80, difficulty="easy")
    add(app, 2, s1, 2, 50, missed=("labs",))
    add(app, 3, s2, 2, 40, critical=True, missed=("labs",), timeout=("labs", "final"), missing=("final",))
    add(app, 4, s3, 3)
    add(app, 5, s3, 4, job="failed")
    add(app, 6, s2, 4, 100, voided_at="2027-02-04T12:00:00+00:00", void_reason="REASON-TEXT")
    add(app, 7, s4, 5, status="in_progress", stage="exam", clock_started_at=None, active_seconds=100, finished_at=None, duration_seconds=None,
        stage_log={"anamnesis": {"seconds": 100, "ended": "completed", "missing": []}}, blocks={})
    # An instructor raised two stages of attempt 2: 50 → 70, now passed.
    app.db._revise_grade({"p_attempt": uid(2), "p_number": 1, "p_admin": ADMIN_A, "p_comments": {}, "p_comment": "", "p_reason": "REASON-TEXT",
                          "p_before": {}, "p_after": {"scores": {**{s: 50 for s in STAGES}, "labs": 100, "final": 75}, "total": 70, "passed": True}})
    # What must never be mixed in: another organisation.
    add(app, 8, STUDENT_B, 2, 5, organization_id=ORG_B)
    return students


def get(client, path="", code=200, **params):
    r = client.get(BASE + path, params=params)
    assert r.status_code == code, r.text
    return r.json()


def names(result):
    return [a["id"] for a in result["attempts"]]


# ── Figures ──────────────────────────────────────────
def test_figures_and_what_they_are_made_of(app, staff, lesson):
    d = get(staff)
    assert d["students"] == {"enrolled": 5, "started": 4, "finished": 3, "graded": 2, "passed": 1}
    assert d["attempts"] == {"started": 6, "finished": 5, "graded": 3, "without_rubric": 0, "in_progress": 1, "submitted": 1, "failed": 1,
                             "review": 0, "published": 0, "voided": 1, "timed": 5, "timed_out": 1, "omitted": 1, "corrected": 1,
                             "with_critical": 1}
    # 80, 70 after the correction, 40. The annulled 100 and the two without a score count nowhere.
    assert d["scores"] == {"graded": 3, "average": 63.3, "median": 70, "lowest": 40, "highest": 80, "passed": 2}
    [case] = d["cases"]
    assert (case["version"], case["students"], case["attempts"], case["finished"], case["average"], case["with_critical"]) == (1, 4, 6, 5, 63.3, 1)
    assert d["level_rules"] == [{"level": "Advanced", "version": 1, "graded": 2}, {"level": "Easy", "version": 1, "graded": 1}]
    assert d["version"]["passing_threshold"] == 60 and d["participants"] is None


def test_stages_use_the_scores_in_force(app, staff, lesson):
    labs = next(s for s in get(staff)["stages"] if s["id"] == "labs")
    assert (labs["graded"], labs["average"], labs["median"], labs["weight"]) == (3, 73.3, 80, 25)  # 80, 100, 40
    assert (labs["finished"], labs["timed_out"], labs["omitted"]) == (5, 1, 0)
    assert (labs["seconds"], labs["allocated"]) == (140, 300)  # 4 × 100 and 300


def test_groups_and_levels(app, staff, lesson):
    d = get(staff)
    assert [(g["name"], g["enrolled"], g["students"], g["attempts"], g["graded"], g["average"], g["passed"]) for g in d["groups"]] == [
        ("Group 1", 2, 2, 3, 3, 63.3, 2), ("Group 2", 2, 2, 3, 1, 40, 0), ("Not in a group", 2, 1, 1, 0, None, 0)]
    assert [(level["id"], level["attempts"], level["graded"], level["average"]) for level in d["levels"]] == [("easy", 1, 1, 80), ("advanced", 5, 2, 55)]


def test_missed_criteria_and_empty_answers_lead_to_their_attempts(app, staff, lesson):
    d = get(staff)
    first, second = d["criteria"][:2]
    assert (first["id"], first["not_met"], first["met"], first["of"], first["critical"]) == ("c_labs", 2, 1, 3, 0)
    assert (second["id"], second["not_met"], second["of"], second["critical"]) == ("c_final", 1, 3, 1)
    assert names(get(staff, "/attempts", missed="c_labs")) == [uid(3), uid(2)]
    empty = next(t for t in d["omissions"] if t["missing"])
    assert (empty["stage"], empty["id"], empty["label"], empty["missing"], empty["of"]) == ("final", "summary", "Conclusion final", 1, 5)
    [found] = get(staff, "/attempts", omitted="final.summary")["attempts"]
    assert (found["id"], found["login"], found["groups"], found["critical"], found["missing"]) == (uid(3), "STU-912", ["Group 1", "Group 2"], 1, 1)


def test_trend_by_day_and_by_week(app, staff, lesson):
    assert get(staff)["trend"] == {"unit": "day", "points": [
        {"start": "2027-02-01", "graded": 1, "average": 80}, {"start": "2027-02-02", "graded": 2, "average": 55}]}
    # 20:00 UTC is already the next day in Tashkent.
    add(app, 20, lesson[0], 2, 60, started_at="2027-02-02T20:00:00+00:00")
    assert get(staff, tz="Asia/Tashkent")["trend"]["points"][-1] == {"start": "2027-02-03", "graded": 1, "average": 60}
    add(app, 21, lesson[0], 2, 90, started_at="2027-03-20T10:00:00+00:00")
    weekly = get(staff)["trend"]
    assert weekly["unit"] == "week" and [p["start"] for p in weekly["points"]] == ["2027-02-01", "2027-03-15"]
    assert weekly["points"][0] == {"start": "2027-02-01", "graded": 4, "average": 62.5}


def test_versions_with_different_rubrics_have_no_common_score(app, staff, lesson):
    add(app, 30, lesson[0], 6, 100, slug=CASE_IDS[1])
    add(app, 31, lesson[1], 6, slug=CASE_IDS[2], status="completed", evaluation={"kind": "review", "positive_points": [], "negative_points": []})
    d = get(staff)
    assert d["versions_scored"] == 2 and [d[k] for k in ("scores", "version", "trend", "criteria")] == [None] * 4
    assert d["students"]["passed"] is None and "average" not in d["stages"][0] | d["groups"][0] | d["levels"][0]
    assert d["attempts"]["without_rubric"] == 1
    assert {(c["graded"], c["average"]) for c in d["cases"]} == {(3, 63.3), (1, 100), (0, None)}
    assert get(staff, version=version_of(app, CASE_IDS[1]))["scores"]["average"] == 100
    assert get(staff, case=app.case_id(CASE_IDS[0]))["scores"]["average"] == 63.3


def test_images_of_several_cases_are_one_line(app, staff, lesson):
    for n, slug in ((40, CASE_IDS[0]), (41, CASE_IDS[1])):
        add(app, n, lesson[0], 7, slug=slug, blocks={"labs": {"tasks": [{"id": f"image_{i}", "label": f"Describe {slug} {i}", "image": str(i)} for i in (1, 2)]}},
            stage_log={s: {"seconds": 1, "ended": "completed", "missing": ["image_1"] if s == "labs" and n == 40 else []} for s in STAGES})
    line = next(t for t in get(staff)["omissions"] if t["image"])
    assert (line["id"], line["label"], line["missing"], line["of"]) == ("image", "Descriptions of the opened images", 1, 2)
    assert names(get(staff, "/attempts", omitted="labs.image")) == [uid(40)]
    of_case = [t for t in get(staff, case=app.case_id(CASE_IDS[0]))["omissions"] if t["image"]]
    assert [(t["id"], t["missing"], t["of"]) for t in of_case] == [("image_1", 1, 1), ("image_2", 0, 1)]


def test_added_questions_of_several_cases_are_one_line(app, staff, lesson):
    for n, slug, own in ((40, CASE_IDS[0], "q_00000001"), (41, CASE_IDS[1], "q_00000002")):
        tasks = [{"id": own, "label": f"Added {n}"}, {"id": "q_0000000f", "label": "May be skipped", "optional": True}, {"id": "summary", "label": f"Reworded {n}"}]
        add(app, n, lesson[0], 7, slug=slug, blocks={"exam": {"tasks": tasks}},
            stage_log={s: {"seconds": 1, "ended": "completed", "missing": [own] if s == "exam" and n == 40 else []} for s in STAGES})
    lines = {t["id"]: t for t in get(staff)["omissions"] if t["stage"] == "exam"}
    assert set(lines) == {"added", "summary"} and (lines["added"]["missing"], lines["added"]["of"]) == (1, 2)
    assert lines["summary"]["label"] == "Conclusion on the physical examination"
    assert names(get(staff, "/attempts", omitted="exam.added")) == [uid(40)]
    of_case = {t["id"]: t["label"] for t in get(staff, case=app.case_id(CASE_IDS[0]))["omissions"] if t["stage"] == "exam"}
    assert of_case["q_00000001"] == "Added 40" and "q_0000000f" not in of_case


# ── Filters ──────────────────────────────────────────
@pytest.mark.parametrize("params, expected", [
    ({}, [7, 6, 5, 4, 3, 2, 1]), ({"level": "easy"}, [1]), ({"group": uid(200)}, [6, 3, 2, 1]), ({"student": uid(102)}, [6, 3]),
    ({"group": uid(201), "student": STUDENT_A}, []), ({"from": "2027-02-02", "to": "2027-02-03"}, [4, 3, 2]), ({"from": "2027-02-05"}, [7]),
    ({"to": "2027-02-01"}, [1]), ({"status": "voided"}, [6]), ({"status": "failed"}, [5]), ({"mode": "exam"}, []),
    # The latest finished one of each student; the unfinished one of the student who has no other.
    ({"attempts": "latest"}, [7, 5, 3, 2])])
def test_filters(app, staff, lesson, params, expected):
    found = get(staff, "/attempts", **params)
    assert (names(found), found["total"]) == ([uid(n) for n in expected], len(expected))
    if "status" not in params:
        d = get(staff, **params)
        assert d["attempts"]["started"] + d["attempts"]["voided"] == len(expected)


def test_the_period_follows_the_time_zone(app, staff, lesson):
    add(app, 50, lesson[0], 9, 60, started_at="2027-02-09T20:00:00+00:00")
    assert names(get(staff, "/attempts", **{"from": "2027-02-10"})) == []
    assert names(get(staff, "/attempts", **{"from": "2027-02-10", "tz": "Asia/Tashkent"})) == [uid(50)]


def test_latest_attempt_of_each_student(app, staff, lesson):
    d = get(staff, attempts="latest")
    assert (d["scores"]["graded"], d["scores"]["average"], d["students"]["passed"]) == (2, 55, 1)  # 70 and 40


@pytest.mark.parametrize("params, status", [
    ({"mode": "both"}, 400), ({"level": "hard"}, 400), ({"attempts": "best"}, 400), ({"tz": "Mars/Base"}, 400), ({"from": "yesterday"}, 400),
    ({"to": "9999-12-31"}, 400), ({"group": "x"}, 400), ({"group": uid(1)}, 404), ({"student": uid(1)}, 404), ({"student": STUDENT_B}, 404),
    ({"case": uid(1)}, 404), ({"version": "x)"}, 400), ({"exam": uid(1)}, 400), ({"mode": "exam", "exam": uid(1)}, 404), ({"organization": ORG_B}, 404)])
def test_wrong_filters_are_refused(app, staff, lesson, params, status):
    for path in ("", "/attempts", "/export.csv"):
        get(staff, path, status, **params)


def test_pages(app, staff, lesson):
    for n in range(300, 350):
        add(app, n, lesson[0], 8, 60)
    first, second = get(staff, "/attempts"), get(staff, "/attempts", page=2)
    assert (first["total"], first["pages"], len(first["attempts"]), len(second["attempts"])) == (57, 2, 50, 7)
    assert len({*names(first), *names(second)}) == 57
    for page in ("0", "-1", "x", "²", "9999999"):
        get(staff, "/attempts", 400, page=page)


def test_more_attempts_than_one_answer_of_the_database(app, staff, lesson):
    for n in range(1000, 1450):
        add(app, n, lesson[0], 8, 60)
    assert get(staff)["attempts"]["started"] == 456


# ── Exams ────────────────────────────────────────────
def test_exams_are_apart_from_practice(app, student, staff, lesson):
    set_rubric(app, CASE_IDS[1], rubric())
    app.groq.evaluator_reply = grader()
    exam_id = create(app, staff, (CASE_IDS[1],), lesson[:2])
    attempt_id = take(student, exam_id)
    evaluated(app, attempt_id)
    assert get(staff)["attempts"]["graded"] == 3
    d = get(staff, mode="exam", exam=exam_id)
    assert (d["students"]["enrolled"], d["students"]["started"], d["scores"]["average"]) == (2, 1, 100)
    assert (d["attempts"]["review"], d["attempts"]["published"]) == (1, 0)
    assert d["participants"] == {"review": 1, "not_started": 1}  # who has not started has not failed
    staff.post(f"/api/admin/exams/{exam_id}/publish", json={"early": True})
    assert get(staff, mode="exam")["attempts"]["published"] == 1
    [a] = get(staff, "/attempts", mode="exam", exam=exam_id, group=uid(200))["attempts"]
    assert (a["state"], a["exam"]["title"], a["exam"]["run"]) == ("published", "Midterm", 1)
    assert get(staff, "/options")["exams"][0]["id"] == exam_id


def test_a_real_attempt_from_start_to_the_figures(app, student, staff):
    """The names of the stored fields are those the site writes, not only those of this file."""
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader({"c_labs_main": {"points": 0, "evidence": [], "feedback": "No."}})
    finish(student, start(app, student, SLUG))
    until(lambda: app.db.tables["attempts"][0]["status"] == "completed")
    begin(app, student, CASE_IDS[1])
    d = get(staff)
    assert (d["attempts"]["started"], d["attempts"]["finished"], d["scores"]["average"]) == (2, 1, 75)
    assert d["criteria"][0]["id"] == "c_labs_main" and d["omissions"] and d["stages"][0]["finished"] == 1


# ── Files ────────────────────────────────────────────
def read(client, kind, **params):
    r = client.get(f"{BASE}/export.{kind}", params=params)
    assert r.status_code == 200, r.text
    assert f"attempts-practice.{kind}" in r.headers["content-disposition"]
    return r.content


def test_csv(app, staff, lesson):
    lines = list(csv.DictReader(io.StringIO(read(staff, "csv", tz="Asia/Tashkent").decode("utf-8-sig"))))
    assert len(lines) == 7
    second = next(r for r in lines if r["attempt_id"] == uid(2))
    assert (second["student_id"], second["groups"], second["mode"], second["level"], second["level_rules_version"], second["case_version"]) == (
        "STU-901", "Group 1", "practice", "Advanced", "1", "1")
    assert (second["score"], second["ai_score"], second["passed"], second["corrected_by_instructor"], second["labs_score"]) == ("70.0", "50", "yes", "yes", "100")
    assert second["started (Asia/Tashkent)"] == "2027-02-02 15:00:00"
    third = next(r for r in lines if r["attempt_id"] == uid(3))
    assert (third["time_ran_out"], third["critical_mistakes"], third["answers_missing"], third["final_ended"], third["final_seconds"]) == (
        "yes", "1", "1", "time ran out", "300")
    pending = next(r for r in lines if r["attempt_id"] == uid(4))
    assert (pending["status"], pending["score"], pending["passed"], pending["critical_mistakes"]) == ("Being evaluated", "", "", "")
    assert [r["attempt_id"] for r in csv.DictReader(io.StringIO(read(staff, "csv", status="voided").decode("utf-8-sig")))] == [uid(6)]


def test_xlsx_has_real_numbers_and_dates(app, staff, lesson):
    book = openpyxl.load_workbook(io.BytesIO(read(staff, "xlsx", group=uid(200))))
    assert book.sheetnames == ["About", "Attempts", "Cases", "Criteria"]
    heading, *lines = book["Attempts"].iter_rows(values_only=True)
    second = next(r for r in (dict(zip(heading, line)) for line in lines) if r["attempt_id"] == uid(2))
    assert (second["score"], second["started (UTC)"], second["time_used_seconds"]) == (70, datetime(2027, 2, 2, 10), 600)
    assert ("Group", "Group 1") in [r[:2] for r in book["About"].iter_rows(values_only=True)]
    [case] = list(book["Cases"].iter_rows(values_only=True))[1:]
    assert case[2:8] == (2, 3, 3, 3, 63.3, 70)
    criterion = list(book["Criteria"].iter_rows(values_only=True))[1]
    assert (criterion[2], criterion[5:10]) == ("c_labs", (3, 1, 0, 2, 0))


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\n=1"])
def test_texts_cannot_run_as_formulas(app, staff, lesson, text):
    add(app, 60, lesson[0], 9, 60, case_title=text)
    [line] = csv.DictReader(io.StringIO(read(staff, "csv", **{"from": "2027-02-09"}).decode("utf-8-sig"), newline=""))
    assert line["case"].startswith("'") and line["case"].replace("'", "") == text
    cell = openpyxl.load_workbook(io.BytesIO(read(staff, "xlsx", **{"from": "2027-02-09"})))["Attempts"]["D2"]
    assert cell.data_type == "s" and cell.value.strip() == text.strip()


@pytest.mark.parametrize("text", ["Midterm;=1+1", 'Midterm;"=1+1"', "Midterm; =1+1", "Midterm;\t@SUM(A1)", "=1;=2", "A\n=1", "A;-1;+1"])
def test_texts_cannot_run_where_semicolons_split_the_line(app, staff, lesson, text):
    add(app, 60, lesson[0], 9, 60, case_title=text)
    raw = read(staff, "csv", **{"from": "2027-02-09"}).decode("utf-8-sig")
    cells = [cell for delimiter in ",;\t" for line in csv.reader(io.StringIO(raw, newline=""), delimiter=delimiter) for cell in line]
    # The crudest reading too: no quotes at all.
    cells += re.split(r"[;,\t\r\n]", raw)
    assert not [c for c in cells if c.strip(" \"\t\r\n").startswith(("=", "+", "-", "@"))]


def test_ids_in_capital_letters(app, staff, lesson):
    group = app.db._insert("groups", {"id": "abcdefab-0000-4000-8000-000000000001", "organization_id": ORG_A, "name": "Letters"})[0]["id"]
    app.db._insert("group_members", {"group_id": group, "student_id": lesson[0]})
    assert get(staff, "/attempts", group=group.upper())["total"] == 2 == get(staff, group=group.upper())["attempts"]["started"]
    version = version_of(app, CASE_IDS[0])
    assert get(staff, "/attempts", version=version.upper(), case=app.case_id(CASE_IDS[0]).upper())["total"] == 7


def test_files_have_no_answers_secrets_or_reasons_and_are_recorded(app, staff, lesson):
    app.db._insert("student_tokens", {"student_id": STUDENT_A, "token_hash": "TOKEN-HASH"})
    book = openpyxl.load_workbook(io.BytesIO(read(staff, "xlsx")))
    seen = read(staff, "csv").decode() + str([list(sheet.iter_rows(values_only=True)) for sheet in book]) + str(get(staff)) + str(get(staff, "/attempts"))
    assert not [t for t in ("SECRET-ANSWER", "REASON-TEXT", "TOKEN-HASH", "password", "WHY") if t in seen]
    entry = app.db.tables["audit_log"][-1]
    assert (entry["action"], entry["organization_id"], entry["details"]["file"], entry["details"]["attempts"]) == ("attempts_exported", ORG_A, "csv", 7)
    app.db.fail_inserts_into.add("audit_log")
    assert staff.get(f"{BASE}/export.csv").status_code == 503  # what cannot be recorded does not happen


# ── Who sees what ────────────────────────────────────
def test_only_the_own_organisation(app, sign_in, lesson):
    other, boss = sign_in(admin_id=ADMIN_B), sign_in(admin_id=SUPER_ADMIN)
    assert names(get(other, "/attempts")) == [uid(8)] and get(other)["students"]["enrolled"] == 1
    assert uid(8) in read(other, "csv").decode() and uid(1) not in read(other, "csv").decode()
    chosen = get(other, "/options")
    assert ([s["login"] for s in chosen["students"]], chosen["groups"], chosen["organizations"]) == (["STU-902"], [], [])
    for path in ("", "/attempts", "/options", "/export.xlsx"):
        assert other.get(BASE + path, params={"organization": ORG_A}).status_code == 404
    assert other.get(BASE, params={"group": uid(200)}).status_code == 404

    assert get(boss, "/attempts")["total"] == 8 and get(boss)["students"]["enrolled"] == 6
    assert names(get(boss, "/attempts", organization=ORG_B)) == [uid(8)]
    assert len(get(boss, "/options")["organizations"]) == 2
    get(boss, "/options", 404, organization=str(uuid.uuid4()))


def test_nothing_yet(app, staff):
    d = get(staff)
    assert d["students"]["enrolled"] == 1 and d["attempts"]["started"] == 0 and d["scores"] is None and d["cases"] == []
    assert get(staff, "/attempts") == {"total": 0, "page": 1, "pages": 1, "attempts": []}
    openpyxl.load_workbook(io.BytesIO(read(staff, "xlsx")))
    assert staff.get(f"{BASE}/export.pdf").status_code == 404
