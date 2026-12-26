"""The case editor in a browser."""
import json
import re

import pytest
from playwright.sync_api import expect

from api import cases
from api.auth import STAFF_COOKIE
from api.editor import WORD_TEMPLATE
from conftest import ADMIN_A, CASE_IDS, SUPER_ADMIN
from exam_ui import expect_stage, field, next_stage, sign_in, start_case
from test_editor import png
from test_word_import import ANSWER

CASE = CASE_IDS[1]


def open_cases(page, admin=SUPER_ADMIN):
    sign_in(page, STAFF_COOKIE, admin_id=admin)
    page.goto("/cases.html")
    expect(page.locator(".card").first).to_be_visible()


def card(page, text):
    return page.locator("section.card", has_text=text)


def go(page, name):
    page.locator("nav button", has_text=name).click()


def expect_saved(page):
    expect(page.locator("#status")).to_have_text("Saved")


def new_version(page):
    open_cases(page)
    card(page, "Michael Carter").get_by_role("button", name="New version").click()
    expect(page.locator("#title")).to_contain_text("version 2")


def row(app, number=2):
    return next(v for v in app.db.tables["case_versions"] if v["version"] == number)


def test_from_a_new_version_to_students(app, page):
    new_version(page)
    go(page, "Rubric")
    for i, stage in enumerate(cases.STAGES):
        page.get_by_role("button", name="+ Criterion").nth(i).click()
        c = page.locator("[data-criterion]").nth(i)
        c.get_by_label("What is expected").fill(f"Idea {i}")
        c.get_by_role("spinbutton", name="Points").fill("5")
        c.get_by_label("Data of the case that support it").fill("Key points")
    page.get_by_label("Pass mark, 0 to 100").fill("60")
    go(page, "Patient")
    page.get_by_label("First words of the patient").fill("Good morning, doctor.")
    expect_saved(page)
    assert row(app)["rubric"]["passing_threshold"] == 60
    assert [c["stage"] for c in row(app)["rubric"]["criteria"]] == list(cases.STAGES)

    go(page, "Check and publish")
    expect(page.get_by_role("button", name="Publish", exact=True)).to_be_disabled()
    page.get_by_role("button", name="Approve the content").click()
    page.get_by_role("button", name="Approve the rubric").click()
    expect(page.locator(".chip", has_text="Approved by ADM-90")).to_have_count(2)
    page.get_by_label("What is new").fill("Rubric added")
    page.get_by_role("button", name="Publish", exact=True).click()
    page.locator("dialog").get_by_role("button", name="Publish").click()
    expect(page.locator("#status")).to_have_text("Published")
    go(page, "Patient")
    expect(page.get_by_label("First words of the patient")).to_be_disabled()
    page.get_by_role("button", name="← All cases").click()
    expect(card(page, "Michael Carter").locator(".version").first).to_contain_text("Rubric added")
    expect(card(page, "Michael Carter").locator(".version").nth(1)).to_contain_text("Archived")
    assert row(app)["status"] == "published"


def test_results_and_images(app, page):
    new_version(page)
    go(page, "Investigations")
    page.get_by_label("Add a result").select_option(label="Troponin")
    new = page.locator("[data-key=troponin]")
    new.get_by_label("Item").fill("Troponin <b>I</b>")
    new.get_by_label("Value").fill("3 ng/L")
    new.get_by_label("Reference range").fill("<14")
    new.get_by_label("Mark").select_option("ok")
    new.locator("input[type=file]").set_input_files({"name": "x.png", "mimeType": "image/png", "buffer": png((40, 30))})
    expect(new.locator(".pic img")).to_be_visible()
    new.get_by_label("Caption (the student sees it)").fill("A picture")
    expect_saved(page)
    stored = row(app)["content"]["en"]["labs"]
    assert list(stored)[-1] == "troponin" and stored["troponin"]["rows"] == [{"k": "Troponin <b>I</b>", "v": "3 ng/L", "r": "<14", "s": "ok"}]
    assert stored["troponin"]["images"][0]["caption"] == "A picture"

    go(page, "Preview")
    for level, hint in (("Easy", True), ("Advanced", False)):
        page.get_by_role("button", name=level, exact=True).click()
        expect(page.locator(".preview")).to_contain_text(f"Before the start ({level})")
        expect(page.locator(".preview")).to_contain_text("Describe the image: A picture")
        assert (page.locator(".preview", has_text="No hints at this level").count() == 0) == hint
    expect(page.locator(".preview b", has_text="I")).to_have_count(0)  # text, not HTML
    page.wait_for_function("[...document.querySelectorAll('.preview img')].every(i => i.complete && i.naturalWidth > 0)")


def stage_card(page, name):
    return page.locator("#section section.card").filter(has=page.get_by_role("heading", name=name, exact=True))


def test_questions_of_the_case_reach_the_student(app, page):
    new_version(page)
    go(page, "Stages and hints")
    exam = stage_card(page, "Physical examination")
    expect(exam.locator(".task")).to_have_count(1)
    expect(exam.get_by_role("checkbox")).to_be_disabled()  # the conclusion
    expect(exam.get_by_role("button", name="Delete: Question 1")).to_be_disabled()
    for text in ("Which side?", "Anything <b>else</b>?"):
        exam.get_by_role("button", name="+ Question").click()
        page.keyboard.type(text)
    exam.get_by_role("checkbox").nth(1).uncheck()
    expect(exam.get_by_role("button", name="Move down: Question 2")).to_be_disabled()  # the conclusion stays last
    exam.get_by_role("button", name="Move up: Question 2").click()
    exam.get_by_label("Question 3", exact=True).fill("What do you conclude?")
    expect_saved(page)
    tasks = row(app)["content"]["en"]["stages"]["exam"]["tasks"]
    assert [(t["label"], t.get("optional", False)) for t in tasks] == [
        ("Anything <b>else</b>?", True), ("Which side?", False), ("What do you conclude?", False)]
    assert tasks[2]["id"] == "summary"

    final = stage_card(page, "Diagnosis and management")
    final.get_by_role("button", name="Delete: Question 2").click()
    page.locator("dialog").get_by_role("button", name="Delete").click()
    expect(final.locator(".task")).to_have_count(2)
    go(page, "Rubric")  # a question can be chosen at once
    page.get_by_role("button", name="+ Criterion").nth(1).click()
    page.get_by_label("Answer it is read from").select_option(label="Which side?")
    expect_saved(page)
    assert row(app)["rubric"]["criteria"][0]["task_id"] == tasks[1]["id"]
    go(page, "Preview")
    page.get_by_role("button", name="Easy", exact=True).click()
    expect(page.locator(".preview li", has_text="Anything <b>else</b>? (optional)")).to_be_visible()

    # Published, as far as a student can tell.
    for v in app.db.tables["case_versions"]:
        if v["case_id"] == row(app)["case_id"]:
            v["status"] = "published" if v["version"] == 2 else "archived"
    start_case(page, CASE)
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    side = field(page, "exam", tasks[1]["id"])
    expect(page.locator("label", has_text="Anything <b>else</b>?")).to_contain_text("(optional)")
    field(page, "exam").fill("Conclusion")
    expect(page.locator("#pstep-exam .p-sub")).to_have_text("Answers 1/2")
    page.locator("#col-exam").get_by_role("button", name="Next").click()
    expect(side).to_be_focused()
    side.fill("Left")
    page.locator("#col-exam").get_by_role("button", name="Next").click()
    expect_stage(page, "preliminary_diagnosis")


def test_a_colleague_changed_the_draft(app, page):
    new_version(page)
    row(app)["revision"] += 1
    page.get_by_label("Specialty").fill("Cardiology")
    expect(page.locator("#status")).to_contain_text("changed in another window")
    page.get_by_role("button", name="← All cases").click()
    page.locator("dialog").get_by_role("button", name="Cancel").click()  # nothing typed is lost without a question
    expect(page.get_by_label("Specialty")).to_have_value("Cardiology")
    page.get_by_role("button", name="← All cases").click()
    page.locator("dialog").get_by_role("button", name="Leave").click()
    expect(page.locator("#title")).to_have_text("Cases")


def test_a_failed_save_is_shown_and_repeated(app, page):
    new_version(page)
    app.db.fail_updates_of = {"case_versions"}
    page.get_by_label("Specialty").fill("Cardiology")
    expect(page.locator("#status")).to_contain_text("Not saved")
    app.db.fail_updates_of = set()
    page.get_by_label("Source or author").fill("Me")
    expect_saved(page)
    assert row(app)["specialty"] == "Cardiology"


def test_word_file(app, page):
    app.groq.evaluator_reply = json.dumps(ANSWER)
    open_cases(page, ADMIN_A)
    page.get_by_role("button", name="Import from Word").click()
    page.get_by_role("button", name="Import", exact=True).click()
    expect(page.locator("dialog")).to_contain_text("Choose a file and tick the box")
    page.get_by_label("Word file").set_input_files(WORD_TEMPLATE)
    page.locator("dialog input[type=checkbox]").check()
    page.get_by_role("button", name="Import", exact=True).click()
    expect(page.locator("#section h2")).to_have_text("Word file")
    expect(page.locator("#section")).to_contain_text("Mother has hypothyroidism.")
    notes = page.locator("#section .check input")
    for i in range(notes.count()):
        notes.nth(i).check()
    expect_saved(page)
    expect(page.locator("nav button", has_text="Word file").locator(".n")).to_have_count(0)
    go(page, "Patient")
    page.locator("details", has_text="Text in the Word file").first.locator("summary").click()
    expect(page.locator("blockquote", has_text="Name: Anna Example")).to_be_visible()


def test_ai_suggestions_are_added_only_on_request(app, page):
    app.groq.evaluator_reply = json.dumps({"criteria": [
        {"stage": "labs", "task_id": "", "expected": text, "alternatives": [], "max_points": 4, "partial_credit": "", "critical": False,
         "orders": [], "image": "", "evidence": "74 nmol/L"} for text in ("First idea", "Second idea")]})
    new_version(page)
    go(page, "Rubric")
    page.get_by_role("button", name="Suggest criteria with AI").click()
    page.locator(".check", has_text="Second idea").locator("input").uncheck()
    assert row(app)["rubric"]["criteria"] == []
    page.get_by_role("button", name="Add the ticked ones").click()
    expect_saved(page)
    assert [c["expected"] for c in row(app)["rubric"]["criteria"]] == ["First idea"]


def test_instructor_sees_shared_cases_but_changes_only_copies(app, page):
    open_cases(page, ADMIN_A)
    shared = card(page, "Michael Carter")
    expect(shared).to_contain_text("Shared by all organisations")
    expect(shared.get_by_role("button")).to_have_text(["View", "Copy"])
    shared.get_by_role("button", name="Copy").click()
    page.locator("dialog").get_by_role("button", name="Copy").click()
    expect(page.locator("#title")).to_contain_text("Copy of Michael Carter")
    page.get_by_label("Specialty").fill("Ours")
    expect_saved(page)


def test_nobody_gets_in_without_sign_in(app, page):
    page.goto("/cases.html")
    expect(page).to_have_url(re.compile("admin.html"))


@pytest.mark.parametrize("width", [320, 390, 768, 1024, 1440])
def test_every_part_fits_the_screen(app, page, width):
    page.set_viewport_size({"width": width, "height": 800})
    new_version(page)
    for name in ("Overview", "Patient", "Examination", "Investigations", "Stages and hints", "Images", "Rubric", "Preview", "Check and publish"):
        go(page, name)
        if name == "Preview":
            page.get_by_role("button", name="Easy", exact=True).click()
            expect(page.locator(".preview")).to_contain_text("Before the start")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
        unnamed = page.evaluate("""[...document.querySelectorAll('#section input:not([hidden]), #section textarea, #section select')]
            .filter(e => !e.labels?.length && !e.getAttribute('aria-label')).length""")
        assert unnamed == 0, name
