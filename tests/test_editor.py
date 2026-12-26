"""The case editor over the API: who may change what, versions, checks before publishing, the rubric, images."""
import io
import json

import pytest
from PIL import Image

from api import authoring, cases
from conftest import ADMIN_B, CASE_IDS, ORG_A, ROOT, SUPER_ADMIN
from test_attempt_clock import pass_time
from test_attempts import act, advance, begin, go_to

CASE = CASE_IDS[1]
V = "/api/admin/case-versions"


def rubric_for(version):
    """A complete rubric for any case, with one criterion per stage."""
    return {"weights": authoring.DEFAULT_WEIGHTS, "passing_threshold": 60, "criteria": [
        {"id": f"c_{stage}", "stage": stage, "task_id": version["tasks"][stage][-1]["id"], "expected": "The main idea",
         "max_points": 5, "evidence": "Key points"} for stage in cases.STAGES]}


def draft_body(version, **changes):
    return {k: version[k] for k in ("revision", "content", "rubric", "specialty", "teaser", "source")} | {"resolved": []} | changes


def save(client, version, **changes):
    return client.put(f"{V}/{version['id']}", json=draft_body(version, **changes))


def published(app, slug=CASE):
    case = next(c for c in app.db.tables["cases"] if c["slug"] == slug)
    return next(v for v in app.db.tables["case_versions"] if v["case_id"] == case["id"] and v["status"] == "published")


def approve_and_publish(client, version, notes="Rubric added"):
    for part in ("content", "rubric"):
        r = client.post(f"{V}/{version['id']}/approve", json={"revision": version["revision"], "part": part})
        assert r.status_code == 200, r.text
        version = r.json()
    r = client.post(f"{V}/{version['id']}/publish", json={"revision": version["revision"], "notes": notes})
    assert r.status_code == 200, r.text
    return version


@pytest.fixture
def boss(sign_in):
    return sign_in(admin_id=SUPER_ADMIN)


@pytest.fixture
def draft(app, boss):
    """The second version of a shared case, as the editor gets it."""
    made = boss.post(f"{V}/{published(app)['id']}/draft", json={}).json()
    return boss.get(f"{V}/{made['id']}").json()


def png(size=(4, 4), **options):
    out = io.BytesIO()
    Image.new("RGB", size, "grey").save(out, "PNG", **options)
    return out.getvalue()


# ── The five cases stay what they are ────────────────
@pytest.mark.parametrize("slug", CASE_IDS)
def test_editing_keeps_every_word_of_a_case(slug):
    """The patient's instructions and the reviewer's facts are the same after a case goes through the editor."""
    content = json.loads((ROOT / f"cases/{slug}.json").read_text(encoding="utf-8"))["en"]
    kept = authoring.clean_content(content, {src for src, _, _ in authoring.image_uses(content)})
    assert kept == content
    assert [list(kept[s]) for s in ("exam", "labs")] == [list(content[s]) for s in ("exam", "labs")]
    assert cases.patient_prompt(kept) == cases.patient_prompt(content)
    assert cases.evaluator_context(kept) == cases.evaluator_context(content)


@pytest.mark.parametrize("slug", CASE_IDS)
def test_a_new_version_of_an_existing_case_needs_only_a_rubric(app, boss, slug):
    made = boss.post(f"{V}/{published(app, slug)['id']}/draft", json={}).json()
    version = boss.get(f"{V}/{made['id']}").json()
    assert version["version"] == 2 and version["content"] == published(app, slug)["content"]["en"]
    assert {p["section"] for p in version["problems"] if p["level"] == "error"} == {"rubric"}
    version = save(boss, version, rubric=rubric_for(version)).json()
    assert [p for p in version["problems"] if p["level"] == "error"] == []


# ── Versions ─────────────────────────────────────────
def test_attempts_keep_the_version_they_began_with(app, boss, student, draft):
    first = published(app)
    before = json.dumps(first)
    attempt = begin(app, student, CASE).json()["attempt_id"]
    content = {**draft["content"], "greeting": "Good morning, doctor."}
    version = save(boss, draft, content=content, rubric=rubric_for(draft)).json()
    approve_and_publish(boss, version)

    assert published(app)["version"] == 2 and first["status"] == "archived"
    assert json.dumps({**first, "status": "published"}) == before
    # The student goes on with version 1, also when starting the case again.
    again = begin(app, student, CASE).json()
    assert again["attempt_id"] == attempt and again["greeting"] == json.loads(before)["content"]["en"]["greeting"]
    row = next(a for a in app.db.tables["attempts"] if a["id"] == attempt)
    assert row["case_version_id"] == first["id"]
    assert student.get(f"/api/cases/{first['case_id']}").json()["unfinished"] == attempt

    row.update(status="submitted")
    fresh = begin(app, student, CASE).json()
    assert fresh["greeting"] == "Good morning, doctor."


def test_archive_and_restore(app, boss, student, draft):
    version = save(boss, draft, rubric=rubric_for(draft)).json()
    first = published(app)
    approve_and_publish(boss, version)
    attempt = begin(app, student, CASE).json()["attempt_id"]
    assert boss.post(f"{V}/{version['id']}/archive", json={}).status_code == 200
    assert CASE not in [c["slug"] for c in app.db.tables["cases"] if c["id"] in {x["id"] for x in student.get("/api/cases").json()}]
    assert begin(app, student, CASE).status_code == 404
    page = "44444444-4444-4444-8444-444444444444"
    assert student.post(f"/api/attempts/{attempt}/open", json={"page": page}).json()["clock"]["status"] == "in_progress"

    assert boss.post(f"{V}/{first['id']}/restore", json={}).status_code == 200  # it never had a rubric: that is fine
    assert published(app)["id"] == first["id"]
    assert boss.post(f"{V}/{first['id']}/restore", json={}).status_code == 409
    actions = [a["action"] for a in app.db.tables["audit_log"]]
    assert actions == ["case_draft_created", "case_content_approved", "case_rubric_approved", "case_published", "case_archived",
                       "case_restored"]
    assert all(a["admin_id"] == SUPER_ADMIN for a in app.db.tables["audit_log"])


def test_a_published_version_cannot_be_changed(app, boss):
    first = published(app)
    seen = boss.get(f"{V}/{first['id']}").json()
    before = json.dumps(app.db.tables["case_versions"])
    assert save(boss, seen, rubric=authoring.blank_rubric()).status_code == 409
    for path, body in (("approve", {"revision": 0, "part": "rubric"}), ("publish", {"revision": 0, "notes": "x"}), ("discard", {"revision": 0})):
        assert boss.post(f"{V}/{first['id']}/{path}", json=body).status_code == 409
    assert boss.post(f"{V}/{first['id']}/assets", content=png(), headers={"Content-Type": "image/png"}).status_code == 409
    assert boss.delete(f"{V}/{first['id']}/assets/{seen['images'][0]['id']}").status_code == 409
    assert json.dumps(app.db.tables["case_versions"]) == before


def test_one_draft_per_case_and_discarding_it(app, boss, draft):
    again = boss.post(f"{V}/{published(app)['id']}/draft", json={}).json()
    assert again == {"id": draft["id"], "existing": True}
    images = len(app.db.tables["case_assets"])
    assert boss.post(f"{V}/{draft['id']}/discard", json={"revision": 5}).status_code == 409
    assert boss.post(f"{V}/{draft['id']}/discard", json={"revision": 0}).status_code == 200
    assert len(app.db.tables["case_assets"]) == images - len(draft["images"])
    assert published(app)["version"] == 1


def test_two_editors_do_not_overwrite_each_other(boss, draft):
    assert save(boss, draft, teaser="Mine").status_code == 200
    late = save(boss, draft, teaser="Theirs")
    assert late.status_code == 409 and "changed" in late.json()["detail"]
    assert boss.get(f"{V}/{draft['id']}").json()["teaser"] == "Mine"


# ── Approval ─────────────────────────────────────────
def test_changes_withdraw_the_approval(boss, draft):
    version = save(boss, draft, rubric=rubric_for(draft)).json()

    def approve(v, part):
        return boss.post(f"{V}/{v['id']}/approve", json={"revision": v["revision"], "part": part}).json()
    version = approve(approve(version, "content"), "rubric")
    assert version["content_approved"]["by"] == "ADM-90" and version["rubric_approved"]
    same = save(boss, version).json()  # nothing changed
    assert same["revision"] == version["revision"] and same["rubric_approved"]

    rubric = {**version["rubric"], "passing_threshold": 70}
    version = save(boss, version, rubric=rubric).json()
    assert version["content_approved"] and not version["rubric_approved"]
    r = boss.post(f"{V}/{version['id']}/publish", json={"revision": version["revision"], "notes": "x"})
    assert r.status_code == 409 and "approved" in r.json()["detail"]
    version = save(boss, approve(version, "rubric"), content={**version["content"], "greeting": "Hi."}).json()
    assert not version["content_approved"] and not version["rubric_approved"]


def test_the_order_of_results_is_a_change(boss, draft):
    labs = dict(reversed(draft["content"]["labs"].items()))
    version = save(boss, draft, content={**draft["content"], "labs": labs}).json()
    assert version["revision"] == 1 and list(version["content"]["labs"]) == list(labs)


@pytest.mark.parametrize("change, message", [
    (lambda r: r["weights"].update(final=29), "make 99%"),
    (lambda r: r.update(passing_threshold=None), "pass mark"),
    (lambda r: r["criteria"].pop(), "at least one criterion"),
    (lambda r: r["criteria"][0].update(applies_when="If asked"), "at least one criterion"),
    (lambda r: r["criteria"][0].update(expected=" "), "expected answer"),
    (lambda r: r["criteria"][0].update(max_points=None), "points"),
    (lambda r: r["criteria"][0].update(evidence=""), "support it"),
    (lambda r: r["criteria"][3].update(task_id="summary"), "no longer in the case"),
    (lambda r: r["criteria"][3].update(orders=["troponin"]), "no result for"),
    (lambda r: r["criteria"][0].update(image="images/cases/adrenal-macs-carter/ct-adrenal.png"), "not shown at this stage"),
])
def test_an_incomplete_rubric_cannot_be_approved(boss, draft, change, message):
    rubric = json.loads(json.dumps(rubric_for(draft)))
    change(rubric)
    version = save(boss, draft, rubric=rubric).json()
    assert any(message in p["text"] for p in version["problems"] if p["level"] == "error"), version["problems"]
    r = boss.post(f"{V}/{version['id']}/approve", json={"revision": version["revision"], "part": "rubric"})
    assert r.status_code == 409


@pytest.mark.parametrize("change, message", [
    (lambda c: c.update(correct_diagnosis=""), "correct diagnosis"),
    (lambda c: c["patient"].update(age=None), "age"),
    (lambda c: c.update(labs={}), "no results"),
    (lambda c: c["exam"].update(general={"rows": []}), "there is no result"),
    (lambda c: c["labs"]["adrenal_ct"].update(rows=[]), "report of the image"),
    (lambda c: c["labs"]["adrenal_ct"]["images"][0].update(caption=""), "no caption"),
    (lambda c: c["stages"].update(final={"duration": 600}), "it must be 25"),
])
def test_incomplete_content_cannot_be_approved(boss, draft, change, message):
    content = json.loads(json.dumps(draft["content"]))
    change(content)
    version = save(boss, draft, content=content).json()
    assert any(message in p["text"] for p in version["problems"] if p["level"] == "error"), version["problems"]
    r = boss.post(f"{V}/{version['id']}/approve", json={"revision": version["revision"], "part": "content"})
    assert r.status_code == 409


def test_contradictions_are_pointed_out(boss, draft):
    content = json.loads(json.dumps(draft["content"]))
    content["patient"]["age"] = 45
    content["exam"]["anthropometry"]["rows"][0]["v"] = "27 kg/m²"
    content["labs"]["electrolytes"]["rows"][1]["v"] = "2.9 mmol/L"
    found = [p["text"] for p in save(boss, draft, content=content).json()["problems"] if p["level"] == "warning"]
    for part in ("differs from the age", "bmi 31 kg/m² (", "but it is marked as normal"):
        assert any(part in text for text in found), found


@pytest.mark.parametrize("change", [
    {"content": {"secret": 1}}, {"content": {"exam": {"invented_test": {}}}}, {"content": {"patient": {"age": "54"}}},
    {"content": {"labs": {"cbc": {"images": [{"src": "images/cases/other.png"}]}}}}, {"content": {"case_title": "x\x00"}},
    {"content": {"exam": {"vitals": {"rows": [{"k": "a", "v": "b", "s": "<b>"}]}}}}, {"content": []}, {"teaser": "x" * 501},
    {"rubric": {"weights": {"final": 30.5}}}, {"rubric": {"passing_threshold": 101}}, {"rubric": {"criteria": [{"stage": "labs", "max_points": -1}]}},
    {"rubric": {"criteria": [{"stage": "bonus"}]}}, {"rubric": {"criteria": [{"id": "c_1", "stage": "labs"}] * 2}},
    {"content": {"hints": {"advanced": {"exam": ["x"]}}}}])
def test_what_no_draft_may_hold(boss, draft, change):
    assert save(boss, draft, **change).status_code == 400
    assert boss.get(f"{V}/{draft['id']}").json()["revision"] == 0


# ── Who may do what ──────────────────────────────────
def test_instructors_copy_shared_cases_and_change_their_own(app, staff, sign_in, student, other_student):
    shared = published(app)["id"]
    assert staff.get(f"{V}/{shared}").json()["may_change"] is False
    for path in ("draft", "archive", "restore", "discard"):
        assert staff.post(f"{V}/{shared}/{path}", json={}).status_code == 403
    copy = staff.get(f"{V}/{staff.post(f'{V}/{shared}/copy', json={}).json()['id']}").json()
    assert copy["version"] == 1 and copy["may_change"] and not copy["shared"] and len(copy["images"]) == 3
    version = save(staff, copy, rubric=rubric_for(copy), teaser="Male, 54. Ours.").json()
    approve_and_publish(staff, version)
    assert "Male, 54. Ours." in [c["teaser"] for c in student.get("/api/cases").json()]
    assert "Male, 54. Ours." not in [c["teaser"] for c in other_student.get("/api/cases").json()]

    # Another organisation does not even learn that it exists.
    stranger, image = sign_in(admin_id=ADMIN_B), copy["images"][0]["id"]
    assert copy["case_id"] not in [c["id"] for c in stranger.get("/api/admin/cases").json()]
    for method, path in (("GET", ""), ("PUT", ""), ("GET", "/preview/easy"), ("GET", f"/assets/{image}"), ("DELETE", f"/assets/{image}"),
                         *(("POST", p) for p in ("/draft", "/copy", "/discard", "/approve", "/publish", "/archive", "/restore",
                                                 "/assets", "/suggest-criteria"))):
        assert stranger.request(method, f"{V}/{copy['id']}{path}", json=None if method == "GET" else {}).status_code == 404, path


def test_the_list_holds_no_answers(app, staff):
    listed = staff.get("/api/admin/cases").json()
    assert len(listed) == 5 and all(c["shared"] and not c["may_change"] for c in listed)
    assert set(listed[0]["versions"][0]) == {"id", "version", "status", "title", "specialty", "change_notes", "created_at",
                                             "updated_at", "published_at", "published_by"}


def test_students_never_see_a_draft(app, boss, student):
    made = boss.post("/api/admin/cases", json={"title": "Secret diagnosis"}).json()["id"]
    case = next(v["case_id"] for v in app.db.tables["case_versions"] if v["id"] == made)
    assert case not in [c["id"] for c in student.get("/api/cases").json()]
    assert student.get(f"/api/cases/{case}").status_code == 404
    assert app.db.tables["cases"][-1]["organization_id"] == ORG_A
    assert boss.post(f"{V}/{made}/discard", json={"revision": 0}).status_code == 200
    assert case not in [c["id"] for c in app.db.tables["cases"]]


def test_the_rubric_and_editing_data_do_not_reach_students(app, boss, student, draft):
    version = save(boss, draft, rubric=rubric_for(draft)).json()
    approve_and_publish(boss, version, notes="internal-note")
    seen = student.get("/api/cases").text + student.get(f"/api/cases/{app.case_id(CASE)}").text + begin(app, student, CASE).text
    for secret in ("criteria", "passing_threshold", "The main idea", "internal-note", "correct_diagnosis"):
        assert secret not in seen


# ── Images ───────────────────────────────────────────
def test_images(app, boss, draft):
    exif = Image.Exif()
    exif[0x010E] = "Patient John Doe"
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "grey").save(out, "JPEG", exif=exif, comment=b"John Doe")
    r = boss.post(f"{V}/{draft['id']}/assets", content=out.getvalue(), headers={"Content-Type": "image/jpeg"})
    added = r.json()
    stored = boss.get(f"{V}/{draft['id']}/assets/{added['id']}")
    assert stored.headers["content-type"] == "image/jpeg" and b"John Doe" not in stored.content
    assert Image.open(io.BytesIO(stored.content)).size == (8, 8)

    content = json.loads(json.dumps(draft["content"]))
    content["exam"]["general"]["images"] = [{"src": added["src"], "caption": "Face"}]
    version = save(boss, draft, content=content).json()
    assert boss.delete(f"{V}/{draft['id']}/assets/{added['id']}").status_code == 409  # in use
    save(boss, version, content=draft["content"])
    assert boss.delete(f"{V}/{draft['id']}/assets/{added['id']}").status_code == 200
    assert boss.get(f"{V}/{draft['id']}/assets/{added['id']}").status_code == 404


@pytest.mark.parametrize("data, kind, status", [
    (b"<svg onload=alert(1)>", "image/png", 400), (b"<svg/>", "image/svg+xml", 415), (png()[:40], "image/png", 400),
    (b"", "image/jpeg", 400), (png((5000, 4100)), "image/png", 400)])
def test_other_files_are_not_images(app, boss, draft, data, kind, status):
    before = len(app.db.tables["case_assets"])
    assert boss.post(f"{V}/{draft['id']}/assets", content=data, headers={"Content-Type": kind}).status_code == status
    assert len(app.db.tables["case_assets"]) == before


# ── Preview and hints ────────────────────────────────
def test_preview_shows_what_the_student_gets(app, boss, student, draft):
    content = {**draft["content"], "hints": {"easy": {"exam": ["Look at the skin."]}}}
    save(boss, draft, content=content)
    seen = {level: boss.get(f"{V}/{draft['id']}/preview/{level}").json() for level in ("easy", "intermediate", "advanced")}
    exam = {level: p["stages"][1]["hints"] for level, p in seen.items()}
    assert exam["easy"] == ["Look at the skin."] and exam["intermediate"] and exam["advanced"] == []
    for p in seen.values():  # the same facts and questions at every level
        assert [[(r["key"], r["rows"]) for r in s["results"]] for s in p["stages"]] == [
            [(r["key"], r["rows"]) for r in s["results"]] for s in seen["easy"]["stages"]]
        assert [[t["id"] for t in s["tasks"]] for s in p["stages"]] == [[t["id"] for t in s["tasks"]] for s in seen["easy"]["stages"]]
    text = json.dumps(seen)
    assert draft["content"]["correct_diagnosis"] not in text and "7 HU" not in text
    ct = next(r for r in seen["easy"]["stages"][3]["results"] if r["key"] == "adrenal_ct")
    assert boss.get(ct["images"][0]["src"]).status_code == 200
    assert app.db.tables["attempts"] == []


def test_hints_of_the_case_replace_the_common_ones(app, boss, student, draft):
    content = {**draft["content"], "hints": {"easy": {"anamnesis": ["Ask about the stone."]}}}
    version = save(boss, draft, content=content, rubric=rubric_for(draft)).json()
    approve_and_publish(boss, version)
    assert begin(app, student, CASE, difficulty="easy").json()["hints"]["anamnesis"] == ["Ask about the stone."]


# ── AI suggestions for the rubric ────────────────────
def test_suggested_criteria_must_be_supported_by_the_case(app, boss, draft):
    good = {"stage": "labs", "task_id": "task_answer", "expected": "Names the raised cortisol", "alternatives": ["MACS"], "max_points": 4,
            "partial_credit": "", "critical": False, "orders": ["dexamethasone_test", "troponin"], "image": "",
            "evidence": "Cortisol after 1 mg dexamethasone: 74 nmol/L"}
    app.groq.evaluator_reply = json.dumps({"criteria": [
        good, {**good, "evidence": "Cortisol after 1 mg dexamethasone: 174 nmol/L"}, {**good, "stage": "bonus"},
        {**good, "stage": "final", "task_id": "nothing", "max_points": 99, "image": "image1"}]})
    r = boss.post(f"{V}/{draft['id']}/suggest-criteria", json={}).json()
    assert r["left_out"] == 2 and len(r["criteria"]) == 2
    assert r["criteria"][0]["orders"] == ["dexamethasone_test"] and r["criteria"][0]["task_id"] == "task_answer"
    assert (r["criteria"][1]["task_id"], r["criteria"][1]["max_points"], r["criteria"][1]["image"]) == (None, None, None)
    assert boss.get(f"{V}/{draft['id']}").json()["rubric"]["criteria"] == []  # nothing is saved
    authoring.clean_rubric({"criteria": r["criteria"]}, [i["src"] for i in draft["images"]])

    app.groq.evaluator_reply = "not json"
    assert boss.post(f"{V}/{draft['id']}/suggest-criteria", json={}).status_code == 502


# ── Questions of the case ────────────────────────────
OWN = "q_0123abcd"
SKIP = "q_89abcdef"


def questions(version, stage="exam"):
    """An added question, one that may be skipped, and the conclusion in other words."""
    return [{"id": OWN, "label": "Which side?", "placeholder": "Left or right"}, {"id": SKIP, "label": "Anything else?", "optional": True},
            {"id": version["tasks"][stage][-1]["id"], "label": "Your conclusion"}]


def with_tasks(version, **tasks):
    stages = {**version["content"]["stages"], **{s: {**version["content"]["stages"].get(s, {}), "tasks": t} for s, t in tasks.items()}}
    return {**version["content"], "stages": stages}


@pytest.mark.parametrize("slug", CASE_IDS)
def test_the_five_cases_ask_what_they_asked(app, student, slug):
    opened = begin(app, student, slug).json()["tasks"]
    assert {s: [t["id"] for t in tasks] for s, tasks in opened.items()} == {
        "anamnesis": ["summary"], "exam": ["summary"], "preliminary_diagnosis": ["text"], "labs": ["task_answer"],
        "final": ["diagnosis", "non_clinical_diagnosis", "treatment_plan"]}
    assert not any("optional" in t for tasks in opened.values() for t in tasks)
    assert opened["labs"][0]["label"].startswith("Please interpret your findings")


def test_questions_of_a_case_from_the_editor_to_the_submitted_work(app, boss, student, other_student, draft):
    running = begin(app, student, CASE).json()  # on version 1, which has the common questions
    plan = [{"id": "diagnosis", "label": "Diagnosis"}]
    version = save(boss, draft, content=with_tasks(draft, exam=questions(draft), final=plan)).json()
    version = save(boss, version, rubric=rubric_for(version)).json()
    assert version["content"]["stages"]["exam"]["tasks"] == questions(draft)
    assert [t["id"] for t in version["tasks"]["exam"]] == [OWN, SKIP, "summary"]
    approve_and_publish(boss, version)

    go_to(student, running["attempt_id"], "exam")
    assert advance(student, running["attempt_id"], "exam").json()["clock"]["stage"] == "preliminary_diagnosis"

    fresh = begin(app, other_student, CASE, difficulty="advanced").json()
    exam = fresh["tasks"]["exam"]
    assert [(t["id"], t["label"], t["placeholder"], t.get("optional")) for t in exam] == [  # no hints at this level
        (OWN, "Which side?", "Your answer...", None), (SKIP, "Anything else?", "Your answer...", True),
        ("summary", "Your conclusion", "Your answer...", None)]
    attempt = fresh["attempt_id"]
    go_to(other_student, attempt, "exam")
    refused = advance(other_student, attempt, "exam", {"summary": "Done", SKIP: ""})
    assert (refused.status_code, refused.json()["missing"]) == (422, [OWN])
    assert advance(other_student, attempt, "exam", {OWN: "Left"}).json()["stage_log"]["exam"]["missing"] == []
    go_to(other_student, attempt, "final")
    assert advance(other_student, attempt, "final", {"diagnosis": "D"}).json()["clock"] == {"status": "submitted"}
    row = next(a for a in app.db.tables["attempts"] if a["id"] == attempt)
    assert (row["diagnosis"], row["treatment_plan"]) == ("D", "")
    assert row["blocks"]["exam"][OWN] == "Left" and row["blocks"]["exam"][SKIP] == ""
    assert row["blocks"]["exam"]["tasks"][1] == {"id": SKIP, "label": "Anything else?", "optional": True}


def test_time_running_out_omits_only_required_answers(app, boss, student, draft):
    version = save(boss, draft, content=with_tasks(draft, anamnesis=questions(draft)), rubric=rubric_for(draft)).json()
    approve_and_publish(boss, version)
    attempt = begin(app, student, CASE).json()["attempt_id"]
    pass_time(app, 310)
    assert act(student, attempt, "open").json()["stage_log"]["anamnesis"]["missing"] == [OWN, "summary"]


def test_questions_keep_their_ids_in_later_versions_and_copies(app, boss, draft):
    version = save(boss, draft, content=with_tasks(draft, exam=questions(draft)), rubric=rubric_for(draft)).json()
    approve_and_publish(boss, version)
    for path in ("draft", "copy"):
        made = boss.post(f"{V}/{version['id']}/{path}", json={}).json()["id"]
        assert boss.get(f"{V}/{made}").json()["content"]["stages"]["exam"]["tasks"] == questions(draft)


def test_a_list_replaces_the_single_question(boss, draft):
    version = save(boss, draft, content=with_tasks(draft, labs=[{"label": "New"}, {"id": "task_answer", "label": "Conclude"}])).json()
    assert "question" not in version["content"]["stages"]["labs"]
    assert authoring.TASK_ID.match(version["tasks"]["labs"][0]["id"]) and version["tasks"]["labs"][1]["label"] == "Conclude"


@pytest.mark.parametrize("stage, tasks", [
    ("exam", []), ("exam", [{"id": OWN, "label": "x"}]), ("exam", [{"id": "summary", "label": "x", "optional": True}]),
    ("exam", [{"id": "summary", "label": "x"}, {"id": OWN, "label": "after the conclusion"}]),
    ("exam", [{"id": OWN, "label": "x"}, {"id": OWN, "label": "y"}, {"id": "summary", "label": "z"}]),
    ("exam", [{"id": "transcript", "label": "x"}, {"id": "summary", "label": "z"}]),
    ("exam", [{"id": "image_1", "label": "x"}, {"id": "summary", "label": "z"}]),
    ("exam", [{"id": "summary", "label": "x", "optional": "no"}]), ("exam", [{"id": "summary", "label": "x", "level": "easy"}]),
    ("exam", [{"label": "x"}] * 12 + [{"id": "summary", "label": "z"}]), ("exam", "summary"),
    ("final", [{"id": "treatment_plan", "label": "x"}])])
def test_questions_no_draft_may_hold(boss, draft, stage, tasks):
    assert save(boss, draft, content=with_tasks(draft, **{stage: tasks})).status_code == 400
    assert boss.get(f"{V}/{draft['id']}").json()["revision"] == 0


def test_questions_are_checked_before_publishing(boss, draft):
    tasks = questions(draft)
    tasks[0]["label"] = " "
    rubric = rubric_for(draft)
    rubric["criteria"] += [{**rubric["criteria"][1], "id": "c_skip", "task_id": SKIP}, {**rubric["criteria"][1], "id": "c_gone", "task_id": "q_00000000"}]
    found = {(p["level"], p["section"]): p["text"] for p in reversed(save(
        boss, draft, content=with_tasks(draft, exam=tasks), rubric=rubric).json()["problems"])}
    assert found["error", "stages"] == "Physical examination: question 1 is empty"
    assert "no longer in the case" in found["error", "rubric"]
    version = boss.get(f"{V}/{draft['id']}").json()
    assert any("“Anything else?” is optional" in p["text"] for p in version["problems"] if p["level"] == "warning")
