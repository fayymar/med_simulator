"""The case screen in a browser: search, own requests, images, levels, reading finished stages, screen sizes."""
import re

import pytest
from playwright.sync_api import expect

from conftest import CASE_IDS
from exam_ui import ask, cards, expect_stage, field, next_stage, open_case, order, show, start_case
from test_attempt_clock import saved

MACS = CASE_IDS[1]


def go_to_labs(page, case_id=CASE_IDS[0]):
    start_case(page, case_id)
    for stage in ("anamnesis", "exam", "preliminary_diagnosis"):
        next_stage(page, stage)
    expect_stage(page, "labs")


def found(page, text):
    page.fill("#search-labs", text)
    return page.evaluate("[...document.querySelectorAll('#catalogue-labs input')].map(i => i.value)")


def test_search(app, page):
    go_to_labs(page)
    assert found(page, "FBC")[0] == "cbc"
    assert found(page, "ACTH")[0] == "acth"
    assert found(page, "salivary")[:2] == ["salivary_cortisol", "salivary_cortisol_late_night"]
    assert "salivary_cortisol" in found(page, "salivry cortisl")    # misspelt
    assert found(page, "adrenal ct")[0] == "adrenal_ct"
    assert found(page, "estradiol") == ["oestradiol"]              # American spelling
    assert found(page, "zzzz") == []
    found(page, "blood pressure")
    expect(page.locator("#catalogue-labs")).to_contain_text("belongs to the physical examination")

    # What was ticked stays ticked while the search changes.
    page.fill("#search-labs", "troponin")
    page.check("#catalogue-labs input[value=troponin]")
    page.fill("#search-labs", "lactate")
    page.check("#catalogue-labs input[value=lactate]")
    expect(page.locator("#picked-labs")).to_have_text("Lactate; Troponin")
    page.click("#order-btn-labs")
    expect(cards(page, "labs")).to_have_count(2)
    page.fill("#search-labs", "troponin")
    expect(page.locator("#catalogue-labs input[value=troponin]")).to_be_disabled()


def test_request_in_own_words(app, page):
    go_to_labs(page)
    page.fill("#search-labs", "cortisol")
    page.click(".request-own")
    expect(page.locator("#catalogue-labs")).to_contain_text("may mean one of these")
    page.check("#catalogue-labs input[value=salivary_cortisol]")
    page.click("#order-btn-labs")
    expect(cards(page, "labs")).to_contain_text(["Salivary cortisol"])
    expect(cards(page, "labs").first).to_contain_text("The information you requested is not available.")

    attack = "<img src=x id=injected>"
    page.fill("#search-labs", attack)
    page.click(".request-own")
    expect(cards(page, "labs").last).to_contain_text(attack)
    page.fill("#search-labs", "Кортизол")
    page.click(".request-own")
    expect(page.locator("#col-labs .lang-warning")).to_be_visible()
    page.reload()
    expect(cards(page, "labs").last).to_contain_text(attack)
    assert page.locator("#injected").count() == 0
    assert [o["item_key"] for o in app.db.tables["attempt_orders"]] == ["salivary_cortisol", "own:img src x id injected"]


def test_a_lost_order_can_be_repeated(app, page):
    go_to_labs(page)
    page.fill("#search-labs", "troponin")
    page.check("#catalogue-labs input[value=troponin]")
    page.context.set_offline(True)
    page.click("#order-btn-labs")
    expect(page.locator("#notice")).to_contain_text("Connection error")
    page.context.set_offline(False)
    page.click("#order-btn-labs")
    expect(cards(page, "labs")).to_have_count(1)


def test_images_are_described_next_to_the_image(app, page):
    go_to_labs(page, MACS)
    order(page, "labs", ["adrenal_mri"])
    fields = page.locator("#groupresults-labs .image-task .col-textarea")
    expect(fields).to_have_count(2)
    expect(page.locator("#pstep-labs .p-sub")).to_have_text("Answers 0/3")
    field(page, "labs", "task_answer").fill("Everything about the images is here")
    page.click("#colcontent-labs .next-btn")
    expect(fields.first).to_be_focused()
    expect(page.locator("#groupresults-labs .unanswered-note")).to_have_count(2)
    fields.nth(0).fill("First image")

    # The viewer: zoom, close with the keyboard; the text and the clock are not touched.
    page.locator(".result-image button").first.click()
    page.click("#img-viewer-img")
    expect(page.locator("#img-viewer")).to_have_class(re.compile("zoomed"))
    page.keyboard.press("Escape")
    expect(page.locator("#img-viewer")).to_be_hidden()
    expect(fields.nth(0)).to_have_value("First image")
    expect(page.locator("#save-status")).to_have_text("Saved")
    page.reload()
    expect(fields.nth(0)).to_have_value("First image")
    fields.nth(1).fill("Second image")
    page.click("#colcontent-labs .next-btn")
    expect_stage(page, "final")
    assert len(saved(app)["answers"]["labs"]) == 3


def test_levels(app, page):
    open_case(page, CASE_IDS[0])
    expect(page.locator(".level")).to_have_count(3)
    page.check("[name=level][value=easy]")
    page.click("#instr-start-btn")
    expect(page.locator("#col-anamnesis .hints li")).to_have_count(4)
    expect(page.locator("#level-name")).to_have_text("Level: Easy")
    assert saved(app)["difficulty"] == "easy"
    page.goto(f"/exam.html?case={app.case_id(CASE_IDS[1])}")
    page.check("[name=level][value=advanced]")
    page.click("#instr-start-btn")
    expect_stage(page, "anamnesis")
    expect(page.locator(".hints")).to_have_count(0)


def test_a_finished_stage_can_be_read_again(app, page):
    start_case(page, CASE_IDS[0])
    app.groq.patient_replies = ["It hurts here"]
    ask(page, "Where?")
    expect(page.locator("#pstep-exam")).to_be_disabled()
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    expect(page.locator("#col-anamnesis")).to_be_hidden()
    page.click("#pstep-anamnesis")
    expect(page.locator("#chatbody-anamnesis")).to_contain_text("It hurts here")
    expect(page.locator("#chatinput-anamnesis")).to_be_hidden()
    expect(field(page, "anamnesis")).to_be_disabled()
    expect(page.locator("#col-exam")).to_be_hidden()
    page.click("#viewing-back")
    expect(page.locator("#col-exam")).to_be_visible()
    expect(page.locator("#viewing-bar")).to_be_hidden()


def test_other_languages_in_latin_letters_are_only_pointed_out(app, page):
    start_case(page, CASE_IDS[0])
    note = page.locator("#col-anamnesis .lang-note")
    field(page, "anamnesis").fill("BP 180/100, K⁺ 2.9 mmol/L, α-blocker, Conn's, t° 36.6, ≥2 cm")
    expect(note).to_have_count(0)
    field(page, "anamnesis").fill("Bemorda qon bosimi baland, davolash kerak")
    expect(note).to_be_visible()
    page.click("#colcontent-anamnesis .next-btn")
    expect_stage(page, "exam")


@pytest.mark.parametrize("width, height", [(320, 568), (375, 667), (430, 932), (844, 390), (768, 1024), (1024, 768),
                                           (1440, 900), (720, 450)])  # the last one is 1440 at 200% zoom
def test_the_working_area_fits_the_screen(app, page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    start_case(page, MACS)

    def check(stage):
        expect_stage(page, stage)
        seen = page.evaluate("""stage => {
            const col = document.getElementById(`col-${stage}`), next = col.querySelector('.next-btn').getBoundingClientRect();
            return { overflow: document.documentElement.scrollWidth - innerWidth, next: next.bottom <= innerHeight && next.right <= innerWidth,
                     share: col.querySelector('.panes, .writing-body').getBoundingClientRect().height / innerHeight };
        }""", stage)
        assert seen["overflow"] == 0 and seen["next"] and seen["share"] >= 0.4, (stage, seen)

    for stage in ("anamnesis", "exam", "preliminary_diagnosis", "labs", "final"):
        check(stage)
        if stage == "labs":
            order(page, "labs", ["adrenal_mri"])
            check(stage)
        next_stage(page, stage)
    expect(page.locator("#screen-results")).to_be_visible()


def test_a_missing_answer_is_shown_on_a_phone(app, page):
    page.set_viewport_size({"width": 390, "height": 844})
    start_case(page, CASE_IDS[0])
    expect(field(page, "anamnesis")).to_be_hidden()
    page.click("#colcontent-anamnesis .next-btn")
    expect(field(page, "anamnesis")).to_be_focused()
    show(page, "anamnesis", "chat")
    expect(page.locator("#chatinput-anamnesis")).to_be_visible()


@pytest.mark.parametrize("size", [(1280, 800), (390, 844), (320, 568)])
def test_many_questions_leave_room_for_the_results(app, page, size):
    version = next(v for v in app.db.tables["case_versions"] if v["content"]["id"] == CASE_IDS[1])
    version["content"]["en"]["stages"]["exam"] = {"tasks": [
        *({"id": f"q_{i:08x}", "label": f"Question {i}"} for i in range(8)), {"id": "summary", "label": "Conclusion"}]}
    page.set_viewport_size({"width": size[0], "height": size[1]})
    start_case(page, CASE_IDS[1])
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    show(page, "exam", "answers")
    field(page, "exam").scroll_into_view_if_needed()
    answer, results, footer = (page.locator(f"#col-exam {s}").bounding_box() for s in ("#answer-exam-summary", ".pane-answers .col-body", ".col-footer"))
    assert answer["y"] + answer["height"] <= footer["y"] + 1 and results["height"] >= 60
    next_stage(page, "exam")
    expect_stage(page, "preliminary_diagnosis")
