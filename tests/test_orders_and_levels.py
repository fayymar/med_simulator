"""Phase 3 over HTTP: requests in own words, image descriptions, difficulty levels."""
import json
import re

import pytest

from api import catalogue, cases
from conftest import CASE_IDS, ROOT
from test_attempt_clock import OTHER_PAGE, pass_time, saved
from test_attempts import ANSWERS, act, advance, begin, finish, go_to, make_old, order, start, submit

MACS = CASE_IDS[1]  # its MRI has two images


def request(client, attempt_id, text, stage="labs", **more):
    go_to(client, attempt_id, stage)
    return act(client, attempt_id, "orders", stage=stage, text=text, **more)


def recorded(app):
    return [(o["item_key"], o["label"], o["available"], o["requested_as"]) for o in app.db.tables["attempt_orders"]]


# ── The catalogue ────────────────────────────────────
def test_the_catalogue_is_the_same_in_every_case_and_level(app, student):
    opened = [begin(app, student, slug, difficulty=level).json()["catalogue"]
              for slug, level in zip(CASE_IDS, ("easy", "intermediate", "advanced", "easy", "advanced"))]
    assert all(c == catalogue.CATALOGUE for c in opened)


def test_catalogue_names_are_usable():
    for stage, names in catalogue.NAMES.items():
        assert len(set(catalogue.LABELS[stage].values())) == len(names)
        for key, own in names.items():
            assert all(own), key
            assert catalogue.exact(stage, catalogue.LABELS[stage][key]) == [key], key


def test_salivary_cortisol_has_no_invented_result(app, student):
    for slug in CASE_IDS:
        results = order(student, start(app, student, slug), "labs", ["salivary_cortisol", "salivary_cortisol_late_night"]).json()["results"]
        assert [r["available"] for r in results] == [False, False] and all("rows" not in r for r in results)


# ── Requests in own words ────────────────────────────
@pytest.mark.parametrize("text, key", [("FBC", "cbc"), ("  full blood COUNT ", "cbc"), ("potassium", "electrolytes"),
                                       ("Adrenal CT", "adrenal_ct"), ("salivary cortisol", "salivary_cortisol")])
def test_an_exact_name_is_carried_out(app, student, text, key):
    attempt_id = start(app, student, MACS)
    [result] = request(student, attempt_id, text).json()["results"]
    assert result["key"] == key
    [(item, label, available, wording)] = recorded(app)
    assert (item, label, wording) == (key, catalogue.LABELS["labs"][key], " ".join(text.split()))
    assert available == result["available"] == (key != "salivary_cortisol")


@pytest.mark.parametrize("text, among", [("cortisol", "salivary_cortisol"), ("cortisol", "cortisol_morning"),
                                         ("dexamethasone suppression test", "dexamethasone_high"),
                                         ("salivry cortisol", "salivary_cortisol"), ("adrenal ct scan please", "adrenal_ct")])
def test_an_unclear_request_is_never_guessed(app, student, text, among):
    attempt_id = start(app, student)
    answer = request(student, attempt_id, text).json()
    assert answer["results"] == [] and among in answer["choices"]
    assert recorded(app) == []


def test_a_request_the_catalogue_does_not_have(app, student):
    attempt_id = start(app, student)
    for _ in range(2):  # repeated: recorded once
        answer = request(student, attempt_id, "Zebra  assay").json()
        assert answer["results"] == [{"key": "own:zebra assay", "label": "Zebra assay", "available": False}]
    as_written = request(student, attempt_id, "cortisol", as_written=True).json()["results"]
    assert as_written == [{"key": "own:cortisol", "label": "cortisol", "available": False}]
    assert recorded(app) == [("own:zebra assay", "Zebra assay", False, "Zebra assay"), ("own:cortisol", "cortisol", False, "cortisol")]
    results = act(student, attempt_id, "open").json()["results"]["labs"]
    assert results == answer["results"] + as_written
    finish(student, attempt_id)
    assert saved(app)["blocks"]["labs"]["ordered"][0] == "Zebra assay (own request, not available)"
    assert app.groq.patient_requests == []  # the patient is never asked for results


def test_a_request_that_belongs_to_the_other_stage(app, student):
    attempt_id = start(app, student)
    assert request(student, attempt_id, "ECG", "exam").json() == {"results": [], "choices": [], "other_stage": "labs"}
    assert recorded(app) == []


@pytest.mark.parametrize("text", [None, "", "  ", "?!", "x" * 201, 5, ["FBC"]])
def test_invalid_requests(app, student, text):
    assert request(student, start(app, student), text).status_code == 400
    assert recorded(app) == []


# ── Image descriptions ───────────────────────────────
def images(tasks):
    return [t for t in tasks if "image" in t]


def test_every_opened_image_needs_a_description(app, student):
    attempt_id = start(app, student, MACS)
    answer = order(student, attempt_id, "labs", ["adrenal_mri", "electrolytes"]).json()
    asked = images(answer["tasks"])
    assert [t["label"] for t in asked] == ["Describe the image: Axial T1 in-phase", "Describe the image: Axial T1 out-of-phase"]
    assert [t["image"] for t in asked] == [i["id"] for i in answer["results"][0]["images"]]

    r = advance(student, attempt_id, "labs")  # the general answer does not replace them
    assert r.status_code == 422 and r.json()["missing"] == [t["id"] for t in asked]
    one, two = (t["id"] for t in asked)
    act(student, attempt_id, "answers", stage="labs", answers={one: "IMAGE-ONE"})
    assert images(act(student, attempt_id, "open").json()["tasks"]["labs"]) == asked
    assert advance(student, attempt_id, "labs", {}).json()["missing"] == [two]
    assert advance(student, attempt_id, "labs", {two: "IMAGE-TWO"}).status_code == 200
    finish(student, attempt_id)
    labs = saved(app)["blocks"]["labs"]
    assert (labs[one], labs[two], labs["missing"]) == ("IMAGE-ONE", "IMAGE-TWO", [])

    prompt = app.groq.evaluator_requests[0]["body"]["messages"][1]["content"]
    case = json.loads((ROOT / f"cases/{MACS}.json").read_text(encoding="utf-8"))["en"]
    assert "Stage task: Describe the image: Axial T1 in-phase\nStudent's answer: IMAGE-ONE" in prompt
    assert "you cannot see the images" in prompt and case["labs"]["adrenal_mri"]["rows"][0]["v"] in prompt


def test_an_image_comes_without_its_report(app, student):
    for slug in CASE_IDS:
        labs = json.loads((ROOT / f"cases/{slug}.json").read_text(encoding="utf-8"))["en"]["labs"]
        keys = [key for key, r in labs.items() if r.get("images")]
        attempt_id = start(app, student, slug)
        ordered = order(student, attempt_id, "labs", keys)
        seen = ordered.text + act(student, attempt_id, "open").text
        assert all(r["images"] and r["rows"] == [] for r in ordered.json()["results"])
        for row in (row for key in keys for row in labs[key]["rows"] if len(row["v"]) > 12):
            assert json.dumps(row["v"], ensure_ascii=False)[1:-1] not in seen


def test_an_image_not_opened_asks_for_nothing(app, student):
    attempt_id = start(app, student)
    go_to(student, attempt_id, "labs")
    tasks = act(student, attempt_id, "open").json()["tasks"]
    assert not any(images(t) for t in tasks.values())
    unopened = next(a["id"] for a in app.db.tables["case_assets"])
    assert act(student, attempt_id, "answers", stage="labs", answers={f"image_{unopened}": "x"}).status_code == 400
    assert advance(student, attempt_id, "labs").status_code == 200


def test_descriptions_missing_when_the_time_runs_out(app, student):
    attempt_id = start(app, student)
    [task] = images(order(student, attempt_id, "labs", ["adrenal_ct"]).json()["tasks"])
    act(student, attempt_id, "answers", stage="labs", answers=ANSWERS["labs"])
    pass_time(app, 1030)
    assert act(student, attempt_id, "open").json()["stage_log"]["labs"]["missing"] == [task["id"]]


def test_an_attempt_from_phase_2_goes_on_without_descriptions(app, student):
    attempt_id = start(app, student)
    saved(app).update(difficulty=None, difficulty_version=None)
    assert images(order(student, attempt_id, "labs", ["adrenal_ct"]).json()["tasks"]) == []
    opened = act(student, attempt_id, "open").json()
    assert opened["difficulty"] is None and opened["hints"] == {}
    assert finish(student, attempt_id).status_code == 200
    assert "DIFFICULTY LEVEL" not in app.groq.evaluator_requests[0]["body"]["messages"][1]["content"]


# ── Difficulty ───────────────────────────────────────
@pytest.mark.parametrize("level", [None, "", "hard", 1, ["easy"], {}])
def test_unknown_level(app, student, level):
    assert begin(app, student, difficulty=level).status_code == 400
    assert app.db.tables["attempts"] == []


def test_a_page_from_phase_2_is_asked_to_reload(app, student):
    r = student.post("/api/attempts", json={"case_id": app.case_id(CASE_IDS[0]), "minutes": {}, "page": OTHER_PAGE})
    assert (r.status_code, r.json()["code"]) == (409, "reload")


def test_a_level_changes_only_hints_and_grading(app, student):
    seen, prompts = {}, {}
    for level in ("easy", "intermediate", "advanced"):
        opened = begin(app, student, difficulty=level).json()
        seen[level] = opened
        assert opened["difficulty"] == level.capitalize()
        assert set(opened["hints"]) == {"anamnesis"}  # those of later stages are not sent yet
        submit(student, opened["attempt_id"])
        student.post(f"/api/attempts/{opened['attempt_id']}/review", json={})
        prompts[level] = app.groq.evaluator_requests[-1]["body"]["messages"][1]["content"]
    assert [len(seen[level]["hints"]["anamnesis"]) for level in seen] == [4, 1, 0]
    same = [{**o, "attempt_id": 0, "clock": 0, "difficulty": 0, "hints": 0,
             "tasks": {s: [(t["id"], t["label"]) for t in tasks] for s, tasks in o["tasks"].items()}} for o in seen.values()]
    assert same[0] == same[1] == same[2]
    assert {t["placeholder"] for tasks in seen["advanced"]["tasks"].values() for t in tasks} == {"Your answer..."}

    rules = cases.DIFFICULTY[cases.DIFFICULTY_VERSION]
    for level, prompt in prompts.items():
        assert f"DIFFICULTY LEVEL: {rules[level]['name']}\nExpected depth: {rules[level]['required_depth']}" in prompt
    cut = [p[:p.index("DIFFICULTY LEVEL")] + p[p.index("═══ STAGE 1"):] for p in prompts.values()]
    assert cut[0] == cut[1] == cut[2]
    assert [a["difficulty"] for a in student.get("/api/attempts").json()["attempts"]] == ["advanced", "intermediate", "easy"]


def test_hints_name_no_diagnosis_or_test():
    text = json.dumps(cases.DIFFICULTY).lower()
    for word in ("adrenal", "cortisol", "aldosteron", "phaeo", "tumour", "hormon", "blood pressure", "ct", "mri"):
        assert not re.search(rf"\b{word}" + (r"\b" if len(word) < 4 else ""), text), word


def test_going_on_with_a_case_keeps_its_level(app, student):
    begin(app, student, difficulty="easy")
    assert begin(app, student, difficulty="advanced").json()["difficulty"] == "Easy"


def test_an_attempt_from_before_phase_2_can_still_order(app, student):
    attempt_id = start(app, student)
    make_old(app, attempt_id)
    assert student.post(f"/api/attempts/{attempt_id}/orders", json={"stage": "labs", "keys": ["adrenal_ct"]}).status_code == 200
