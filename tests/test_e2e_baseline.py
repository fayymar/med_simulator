"""Main student and instructor journeys in a real browser, with fake AI and database."""
import json

import pytest
from playwright.sync_api import expect

from conftest import CASE_IDS, PASSWORD, ROOT, STUDENT_A
from exam_ui import ask, expect_stage, next_stage, open_case, order, start_case

NOT_AVAILABLE = "The information you requested is not available."


def case_data(case_id):
    return json.loads((ROOT / f"cases/{case_id}.json").read_text(encoding="utf-8"))["en"]


def test_student_journey(app, page):
    page.goto("/")
    page.fill("#login-id", "stu-901")
    page.fill("#login-password", PASSWORD)
    page.click("#login-btn")
    expect(page.locator("#cab-name")).to_have_text("STU-901")
    expect(page.locator("#cab-cases")).to_have_text("0")

    page.evaluate("startCase()")
    expect(page.locator(".case-card")).to_have_count(5)
    page.locator(".case-card").first.click()
    page.click("#instr-start-btn")

    ask(page, "What brings you here?")
    expect(page.locator("#chatbody-anamnesis .msg.patient .bubble").first).to_have_text(case_data(CASE_IDS[0])["greeting"])
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    order(page, "exam", ["vitals"])
    next_stage(page, "exam")
    page.fill("#prelim-text", "My working hypothesis")
    next_stage(page, "preliminary_diagnosis")
    order(page, "labs", ["electrolytes", "troponin"])
    page.fill("#task-labs", "My interpretation")
    next_stage(page, "labs")
    page.fill("#final-diagnosis", "My diagnosis")
    page.fill("#final-treatment", "My plan")
    page.click("#final-submit-btn")
    expect(page.locator("#res-positive .point-item")).to_have_text("✅ Stage 1: asked about the main complaint.")
    expect(page.locator("#res-negative .point-item")).to_have_text("⚠️ Stage 5: no follow-up plan was given.")

    [saved] = app.db.tables["attempts"]
    blocks = saved["blocks"]
    assert saved["student_id"] == STUDENT_A
    assert [m["role"] for m in blocks["anamnesis"]["transcript"]] == ["patient", "student", "patient"]
    assert blocks["exam"]["ordered"] == ["Vital signs (BP, HR, RR, SpO2, t°)"]
    assert blocks["preliminary_diagnosis"]["text"] == "My working hypothesis"
    assert blocks["labs"]["ordered"] == ["Electrolytes (K⁺, Na⁺, Cl⁻)", "Troponin"]
    assert blocks["labs"]["task_answer"] == "My interpretation"
    assert (blocks["final"]["diagnosis"], blocks["final"]["treatment_plan"]) == ("My diagnosis", "My plan")

    page.click("#res-back-btn")
    expect(page.locator("#cab-cases")).to_have_text("1")
    page.click(".cab-attempt")
    expect(page.locator("#rv-details")).to_contain_text("My working hypothesis")
    expect(page.locator("#rv-positive")).to_contain_text("asked about the main complaint")


def test_first_sign_in_requires_a_new_password(app, page):
    app.db.tables["students"][0]["must_change_password"] = True
    page.goto("/")
    page.fill("#login-id", "STU-901")
    page.fill("#login-password", PASSWORD)
    page.click("#login-btn")
    page.fill("#new-password", "new-pass-1")
    page.fill("#new-password2", "new-pass-1")
    page.click("#change-pass-btn")
    expect(page.locator("#cab-name")).to_have_text("STU-901")
    assert app.db.tables["students"][0]["must_change_password"] is False


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_every_result_of_the_case_is_shown_as_written(page, case_id):
    """Ordering the whole catalogue shows exactly the case data; everything else is 'not available'."""
    case = case_data(case_id)
    start_case(page, case_id)
    next_stage(page, "anamnesis")
    for stage in ("exam", "labs"):
        catalogue = page.evaluate(
            f"{'EXAM' if stage == 'exam' else 'LAB'}_GROUPS.flatMap(g => g.items.map(i => [i.key, i.label]))")
        order(page, stage)
        shown = page.evaluate("""s => [...document.querySelectorAll(`#groupresults-${s} > .result-card`)].map(c => ({
            title: c.querySelector('.result-card-title').textContent,
            rows: [...c.querySelectorAll('.result-row')].map(r => ['key', 'val', 'ref'].map(
                k => r.querySelector('.result-' + k)?.textContent || '')),
            images: [...c.querySelectorAll('img')].map(i => i.getAttribute('src')),
        }))""", stage)
        expected = []
        for key, label in catalogue:
            result = case[stage].get(key)
            if result:
                title = result.get("name") or label if stage == "labs" else label
                rows = [[r["k"], r["v"], r.get("r") or ""] for r in result.get("rows") or []]
                expected.append({"title": title, "rows": rows, "images": [i["src"] for i in result.get("images") or []]})
            else:
                expected.append({"title": label, "rows": [["", NOT_AVAILABLE, ""]], "images": []})
        assert shown == expected
        assert set(case[stage]) <= {key for key, _ in catalogue}, "the case has results nobody can order"
        for src in (s for card in shown for s in card["images"]):
            assert page.request.get(f"/{src}").ok, src
        if stage == "exam":
            next_stage(page, "exam")
            next_stage(page, "preliminary_diagnosis")


def test_time_allocation(page):
    open_case(page, CASE_IDS[0])
    minutes = "Object.values(stageMinutes)"
    assert page.evaluate(minutes) == [5, 3, 3, 6, 8]
    expect(page.locator("#instr-total-value")).to_have_text("25 / 25 min")
    page.evaluate("setStageMinutes('final', 20)")  # nothing left to take
    assert page.evaluate(minutes) == [5, 3, 3, 6, 8]
    page.evaluate("setStageMinutes('anamnesis', 0)")  # one minute is the least
    page.evaluate("setStageMinutes('final', 20)")
    assert page.evaluate(minutes) == [1, 3, 3, 6, 12]


def test_time_runs_out_stage_by_stage(app, page):
    page.clock.install()
    start_case(page, CASE_IDS[0])
    for stage, minutes in [("anamnesis", 5), ("exam", 3), ("preliminary_diagnosis", 3), ("labs", 6), ("final", 8)]:
        expect_stage(page, stage)
        page.clock.run_for((minutes * 60 - 1) * 1000)
        expect_stage(page, stage)
        page.clock.run_for(1000)
    expect(page.locator("#screen-results")).to_be_visible()
    [saved] = app.db.tables["attempts"]
    assert saved["duration_seconds"] == 25 * 60


def test_non_english_text_is_stopped(app, page):
    start_case(page, CASE_IDS[0])
    page.fill("#chatinput-anamnesis", "Что вас беспокоит?")
    page.click("#chatsend-anamnesis")
    expect(page.locator(".lang-warning")).to_be_visible()
    assert app.groq.patient_requests == []
    next_stage(page, "anamnesis")
    next_stage(page, "exam")
    page.fill("#prelim-text", "Диагноз")
    next_stage(page, "preliminary_diagnosis")
    expect_stage(page, "preliminary_diagnosis")


def test_instructor_journey(app, api, page):
    api.post("/api/finish-attempt", json={"student_id": STUDENT_A, "case_title": "Test case",
                                          "blocks": {"final": {"diagnosis": "My diagnosis"}}})
    api.post("/api/feedback", json={"student_id": STUDENT_A, "message": "A <b>bug</b>", "page": "home"})
    page.goto("/admin.html")
    page.fill("#li-login", "adm-91")
    page.fill("#li-password", PASSWORD)
    page.click("#li-btn")
    expect(page.locator(".student-name")).to_have_text(["STU-901"])
    expect(page.locator("#fb-badge")).to_have_text("1")

    page.click("#navtab-feedback")
    expect(page.locator(".fb-item-msg")).to_have_text("A <b>bug</b>")
    page.click(".fb-resolve-btn")
    expect(page.locator(".fb-resolve-btn.done")).to_be_visible()

    page.click("#navtab-students")
    page.click(".student-row")
    page.on("dialog", lambda d: d.accept())
    page.click("#reset-pass-btn")
    temporary = page.locator("#reset-pass-result code").inner_text()
    assert api.post("/api/login", json={"login": "STU-901", "password": temporary}).status_code == 200
    page.click(".attempt-row")
    expect(page.locator("#at-details")).to_contain_text("My diagnosis")
