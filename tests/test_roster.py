"""Anonymous IDs, groups and CSV files."""
import pytest

from conftest import ADMIN_B, CASE_IDS, ORG_A, ORG_B, STUDENT_A, STUDENT_B, SUPER_ADMIN


def table(app, name):
    return app.db.tables[name]


def load(staff, csv, commit=False):
    return staff.post("/api/admin/students/import", json={"csv": csv, "commit": commit})


def groups(staff):
    return {g["name"]: g for g in staff.get("/api/admin/groups").json()}


def test_a_file_is_shown_first_and_saved_once(app, staff):
    csv = "\ufeffStudent_ID;Group\r\nstu-901;Group 1\r\nSTU-950;Group 1\r\nSTU-950;Group 2\r\n;\r\nSTU-951;\r\n"
    preview = load(staff, csv).json()
    assert (preview["errors"], preview["new_students"], preview["new_groups"], preview["saved"]) == (0, 2, ["Group 1", "Group 2"], False)
    assert [(r["line"], r["student_id"], r["group"], r["new_student"]) for r in preview["rows"]] == [
        (2, "STU-901", "Group 1", False), (3, "STU-950", "Group 1", True), (4, "STU-950", "Group 2", True), (6, "STU-951", None, True)]
    assert len(table(app, "students")) == 2 and table(app, "groups") == [] and table(app, "audit_log") == []

    before = dict(table(app, "students")[0])
    assert load(staff, csv, True).json()["saved"]
    assert load(staff, csv, True).json()["new_students"] == 0  # the same file again changes nothing
    assert not any(r["changes"] for r in load(staff, csv).json()["rows"])
    assert [s["login"] for s in table(app, "students")] == ["STU-901", "STU-902", "STU-950", "STU-951"]
    assert table(app, "students")[0] == before and table(app, "student_tokens") == []  # nobody's access changes by itself
    assert {n: len(g["student_ids"]) for n, g in groups(staff).items()} == {"Group 1": 2, "Group 2": 1}
    listed = {s["login"]: s["groups"] for s in staff.get("/api/admin/students").json()}
    assert listed == {"STU-901": ["Group 1"], "STU-950": ["Group 1", "Group 2"], "STU-951": []}


@pytest.mark.parametrize("line, error", [
    ("Ivan Petrov,Group 1", "must look like"), ("a@example.com,", "must look like"), ("STU-950,=HYPERLINK(1)", "group may have"),
    ("STU-950,Group 1\nSTU-950,Group 1", "repeats"), ("STU-902,Group 1", "taken"), ("STU-950,Group 1,Ivan", "Too many"),
    ("STU-950,Иванов", "group may have")])
def test_a_line_with_an_error_stops_the_whole_file(app, staff, line, error):
    csv = f"student_id,group\nSTU-960,Group 9\n{line}\n"
    preview = load(staff, csv)
    assert preview.json()["errors"] == 1 and error in preview.json()["rows"][-1]["error"]
    assert not any(word in preview.text for word in ("Ivan", "example", "HYPERLINK", "Иванов"))  # what may be a name is not repeated
    assert load(staff, csv, True).status_code == 400
    assert len(table(app, "students")) == 2 and table(app, "groups") == [] and table(app, "audit_log") == []


@pytest.mark.parametrize("csv", ["", "student_id,name\nSTU-950,Ivan", "student_id,group,email\nSTU-950,1,x", "login\nSTU-950",
                                 "student_id\n", "student_id,student_id\nSTU-950,STU-951", 'student_id\n"STU-9', None, 5])
def test_other_files_are_refused(app, staff, csv):
    assert load(staff, csv, True).status_code == 400
    assert len(table(app, "students")) == 2


def test_new_ids_continue_the_numbers(app, staff):
    make = lambda **body: staff.post("/api/admin/students/create", json=body)  # noqa: E731
    assert make(count=2, group="Group 7").json() == {"students": ["STU-903", "STU-904"]}
    assert make(count=1).json() == {"students": ["STU-905"]}
    assert make(count=1, prefix="med").json() == {"students": ["MED-001"]}
    assert len(groups(staff)["Group 7"]["student_ids"]) == 2
    for bad in ({"count": 0}, {"count": 201}, {"count": "5"}, {"count": True}, {"count": 1, "prefix": "ADM"}, {"count": 1, "prefix": "S1"},
                {"count": 1, "group": "<b>"}):
        assert make(**bad).status_code == 400, bad


def test_groups(app, staff, sign_in):
    group_id = staff.post("/api/admin/groups", json={"name": " Group  1 "}).json()["id"]
    assert staff.post("/api/admin/groups", json={"name": "Group 1"}).status_code == 409
    members, stranger = f"/api/admin/groups/{group_id}/members", sign_in(admin_id=ADMIN_B)
    for _ in range(2):
        assert staff.post(members, json={"add": [STUDENT_A]}).status_code == 200
    assert groups(staff)["Group 1"]["student_ids"] == [STUDENT_A]
    assert staff.post(members, json={"add": [STUDENT_B]}).status_code == 404  # another organisation
    assert groups(stranger) == {} and stranger.post(members, json={"add": [STUDENT_B]}).status_code == 404
    assert stranger.delete(f"/api/admin/groups/{group_id}").status_code == 404

    tokens = staff.post("/api/admin/student-tokens", json={"student_ids": [STUDENT_A]}).json()["tokens"]
    assert tokens[0]["groups"] == ["Group 1"]
    case = f"/api/admin/practice/{app.case_id(CASE_IDS[0])}"
    rule = {"access": "selected", "group_ids": [group_id], "levels": ["easy"]}
    assert staff.put(case, json=rule).status_code == 200
    assert staff.delete(f"/api/admin/groups/{group_id}").status_code == 409  # practice is open to it
    staff.put(case, json={**rule, "access": "everyone"})
    staff.post(members, json={"remove": [STUDENT_A]})
    assert groups(staff)["Group 1"]["student_ids"] == []
    assert staff.delete(f"/api/admin/groups/{group_id}").status_code == 200 and groups(staff) == {}


def test_a_super_admin_works_in_the_own_organisation(app, sign_in):
    boss = sign_in(admin_id=SUPER_ADMIN)
    assert load(boss, "student_id\nSTU-950", True).json()["saved"]
    assert table(app, "students")[-1]["organization_id"] == ORG_A
    table(app, "admins")[-1]["organization_id"] = None
    assert load(boss, "student_id\nSTU-951", True).status_code == 403


# ── Practice ─────────────────────────────────────────
def practice(app, staff, slug=CASE_IDS[0], **rule):
    r = staff.put(f"/api/admin/practice/{app.case_id(slug)}", json={"access": "everyone", "levels": ["easy", "advanced"], **rule})
    return r


def test_who_may_practise_which_case(app, student, staff, other_student):
    from test_attempts import begin, reopen_ok
    listed = lambda client: {c["id"] for c in client.get("/api/cases").json()}  # noqa: E731
    case_id = app.case_id(CASE_IDS[0])
    running = begin(app, student).json()["attempt_id"]

    assert practice(app, staff, access="nobody").status_code == 200
    assert case_id not in listed(student) and len(listed(student)) == 4
    assert student.get(f"/api/cases/{case_id}").status_code == 404
    assert reopen_ok(student, running)  # an attempt already begun goes on
    assert begin(app, student).status_code == 404
    assert len(listed(other_student)) == 5  # each organisation decides for itself

    group_id = staff.post("/api/admin/groups", json={"name": "G"}).json()["id"]
    practice(app, staff, access="selected", group_ids=[group_id])
    assert case_id not in listed(student)
    staff.post(f"/api/admin/groups/{group_id}/members", json={"add": [STUDENT_A]})
    assert case_id in listed(student)
    practice(app, staff, access="selected", student_ids=[STUDENT_A])
    assert case_id in listed(student)
    assert [c["access"] for c in staff.get("/api/admin/practice").json()] == ["selected"] + ["everyone"] * 4


def test_levels_of_practice(app, student, staff):
    from test_attempts import begin
    practice(app, staff)
    assert [l["id"] for l in student.get(f"/api/cases/{app.case_id(CASE_IDS[0])}").json()["levels"]] == ["easy", "advanced"]
    assert begin(app, student, difficulty="intermediate").status_code == 400
    assert begin(app, student, difficulty="easy").status_code == 200


@pytest.mark.parametrize("rule, status", [
    ({"access": "some"}, 400), ({"levels": []}, 400), ({"levels": ["hard"]}, 400), ({"access": "selected"}, 400),
    ({"access": "selected", "student_ids": [STUDENT_B]}, 404), ({"access": "selected", "group_ids": [ORG_B]}, 404),
    ({"access": "selected", "group_ids": "x"}, 400)])
def test_invalid_rules(app, staff, rule, status):
    assert practice(app, staff, **rule).status_code == status and table(app, "practice_access") == []
