"""Groups, an exam and access to practice in a browser, for the instructor and the student."""
import re

from playwright.sync_api import expect

from api.auth import STAFF_COOKIE
from conftest import ADMIN_A, CASE_IDS, STUDENT_A
from exam_ui import expect_stage, next_stage, order, sign_in
from rubric_tools import SLUG, grader, rubric, set_rubric, until
from test_attempts import begin
from test_e2e_grading import fits, picture
from test_exams import clock_time, create, move

STAGES = ("anamnesis", "exam", "preliminary_diagnosis", "labs", "final")


def staff_page(page, path):
    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto(path)


def button(page, name, exact=True):
    return page.get_by_role("button", name=name, exact=exact)


def take_case(page):
    for stage in STAGES:
        if stage == "labs":
            order(page, "labs", ["adrenal_ct"])
        next_stage(page, stage)


def phone(page):
    page.set_viewport_size({"width": 360, "height": 800})
    assert fits(page)


def computer(page):
    page.set_viewport_size({"width": 1440, "height": 900})


def test_an_exam_from_the_form_to_the_published_result(app, page):
    set_rubric(app, SLUG, rubric())
    app.groq.evaluator_reply = grader()
    staff_page(page, "/exams.html")
    button(page, "New exam").click()
    page.get_by_label("Title (students see it)").fill("Midterm <img src=x onerror=alert(1)>")
    page.get_by_label("Instructions for the students").fill("Write in English.\nGood luck.")
    page.get_by_label("Opens").fill(clock_time(-0.2))
    page.get_by_label("Closes").fill(clock_time(0.5))
    page.get_by_label("Time zone").select_option("UTC")
    for _ in range(2):
        button(page, "Add a case").click()
    second = page.get_by_label("Case 2", exact=True)
    assert page.get_by_label("Case 1", exact=True).input_value() != second.input_value()
    page.get_by_label("Level of case 1").select_option("easy")
    page.get_by_label("IDs, or a CSV file with them", exact=True).fill("student_id,group\nstu-901,Group 1\nSTU-999,Group 1")
    button(page, "Add").click()
    expect(page.locator("#people")).to_contain_text("Students: 1")
    expect(page.locator("main")).to_contain_text("Unknown IDs: STU-999")
    expect(page.locator("main")).to_contain_text("cannot start the last ones")
    expect(page.locator("main")).to_contain_text("Students without a valid access token: 1")
    picture(page, "exam-form")
    phone(page)
    computer(page)
    button(page, "Save").click()
    expect(page.locator("main")).to_contain_text("This is a draft")
    expect(page.locator("main")).to_contain_text("has no rubric")
    button(page, "Give to the students").click()
    expect(page.locator("#status")).to_have_text("The students have this exam now")
    expect(page.locator(".participant")).to_contain_text("Not started")
    exam_url = page.url

    sign_in(page)
    page.goto("/index.html#dashboard")
    expect(page.locator("#cab-exams")).to_contain_text("Midterm <img")
    picture(page, "student-dashboard")
    page.click("#cab-exams .case-card")
    expect(page.locator("#instr-case")).to_have_text("Case 1 of 2")
    expect(page.locator("#instr-exam-text")).to_contain_text("Good luck.")
    expect(page.locator("#instr-level")).to_be_hidden()
    expect(page.locator("#instr-rules-list")).to_contain_text("An exam cannot be paused")
    picture(page, "student-exam-start")
    page.click("#instr-start-btn")
    expect_stage(page, "anamnesis")
    expect(page.locator("#pause-btn")).to_be_hidden()
    page.reload()  # goes on with the same case
    take_case(page)
    expect(page.locator("#cover-title")).to_have_text("Your work is saved")
    page.click("#cover-btn")
    expect(page.locator("#instr-case")).to_have_text("Case 2 of 2")
    page.click("#instr-start-btn")
    take_case(page)
    expect(page.locator("#cover-text")).to_contain_text("You have finished this exam")
    until(lambda: all(a["status"] == "completed" for a in app.db.tables["attempts"]))
    page.click("#cover-btn")
    expect(page.locator(".cab-attempt-score").first).to_have_text("Not published yet")
    expect(page.locator(".cab-attempt-title").first).to_contain_text("Midterm")
    page.locator(".cab-attempt").first.click()
    expect(page.locator("#rv-positive")).to_contain_text("when your instructor publishes it")

    page.goto(exam_url)
    row = page.locator(".participant")
    expect(row).to_contain_text("100 / 100 · Passed")
    expect(row).to_contain_text("Ready to publish")
    picture(page, "exam-results")
    phone(page)
    computer(page)
    row.get_by_role("link", name="Open").first.click()
    expect(page.locator("#at-publish")).to_contain_text("cannot see this result yet")
    page.click("#publish-btn")
    expect(page.locator("#at-publish")).to_contain_text("The student can see this result.")
    page.goto(exam_url)
    button(page, "Publish all ready results (1)").click()
    button(page, "Publish").last.click()
    expect(page.locator("#status")).to_have_text("Results published: 1")
    expect(page.locator(".participant > div .chip").first).to_have_text("Published")
    page.goto("/index.html#dashboard")
    expect(page.locator(".cab-attempt-score", has_text="100 / 100")).to_have_count(1)
    assert page.locator("img[src=x]").count() == 0


def test_warnings_and_exceptions(app, page, staff, student):
    begin(app, student)
    exam_id = create(app, staff, assign=False)
    staff_page(page, f"/exams.html#exam={exam_id}")
    expect(page.locator("main")).to_contain_text("Students who have taken these cases before: 1")
    button(page, "Give to the students").click()
    expect(page.locator("dialog")).to_contain_text("STU-901")
    picture(page, "exam-warning")
    button(page, "Go back").click()
    assert app.db.tables["exam_sessions"][0]["status"] == "draft"
    button(page, "Give to the students").click()
    button(page, "Give it to them all the same").click()
    expect(page.locator("#status")).to_have_text("The students have this exam now")

    button(page, "Allow more").click()
    page.get_by_label("Extra attempts at the whole exam").fill("1")
    button(page, "Save").click()
    expect(page.locator("dialog")).to_contain_text("Give a reason")
    page.get_by_label("Reason (kept in the log)").fill("Power cut")
    button(page, "Save").click()
    expect(page.locator(".participant")).to_contain_text("Extra attempts: 1")

    button(page, "Change").click()
    page.get_by_label("Title (students see it)").fill("Another title")
    button(page, "Save").click()
    expect(page.locator("#title")).to_have_text("Another title")
    move(app, opens=1, closes=2)
    sign_in(page)
    page.goto(f"/exam.html?exam={exam_id}")
    expect(page.locator("#cover-title")).to_have_text("The exam is not open")
    page.goto(exam_url := f"/exams.html#exam={exam_id}")
    button(page, "Cancel the exam").click()
    button(page, "Cancel the exam").last.click()
    expect(page.locator("main")).to_contain_text("This exam is cancelled")
    assert exam_url


def test_groups_and_tokens(app, page):
    staff_page(page, "/groups.html")
    button(page, "Import from CSV").click()
    choose = page.get_by_label("CSV file")
    choose.set_input_files({"name": "x.csv", "mimeType": "text/csv", "buffer": b"student_id,group\nIvan,Group 1\n"})
    expect(page.locator("dialog")).to_contain_text("Lines with errors: 1")
    expect(button(page, "Import")).to_be_disabled()
    choose.set_input_files({"name": "x.csv", "mimeType": "text/csv", "buffer": b"student_id,group\nSTU-901,Group 1\nSTU-950,Group 1\n"})
    expect(page.locator("dialog")).to_contain_text("1 new IDs")
    button(page, "Import").click()
    group = page.locator("[data-group='Group 1']")
    expect(group).to_contain_text("Students: 2")

    button(page, "Create IDs").click()
    page.get_by_label("How many").fill("3")
    page.get_by_label("Group (optional)").fill("Group 2")
    button(page, "Create").click()
    expect(page.locator("#status")).to_have_text("Created: STU-951 to STU-953")
    expect(page.locator("[data-group='Group 2']")).to_contain_text("Students: 3")
    group.get_by_label("Take STU-901 out of the group").click()
    expect(group).to_contain_text("Students: 1")
    group.get_by_text("Add students").click()
    group.get_by_label("IDs to add").fill("stu-901")
    group.get_by_role("button", name="Add", exact=True).click()
    expect(group).to_contain_text("Students: 2")
    picture(page, "groups")
    phone(page)

    group.get_by_role("button", name="Issue access tokens to those without one (2)").click()
    with page.expect_download() as download:
        button(page, "Issue").click()
    lines = download.value.path().read_text(encoding="utf-8").splitlines()
    assert lines[0] == '"student_id","group","access_token","valid_until"'
    assert [re.match(r'"(STU-\d+)","Group 1","[\w-]{23}","\d{4}-', l).group(1) for l in lines[1:]] == ["STU-901", "STU-950"]
    button(page, "Close").click()
    expect(group.get_by_role("button", name="Issue new tokens to all")).to_be_visible()


def test_access_to_practice(app, page):
    staff_page(page, "/exams.html#practice")
    card = page.locator("[data-case]").first
    card.get_by_label("Who may practise").first.select_option("nobody")
    card.get_by_role("button", name="Save").click()
    expect(page.locator("#status")).to_contain_text("Saved")
    second = page.locator("[data-case]").nth(1)
    second.get_by_label("Intermediate").uncheck()
    second.get_by_role("button", name="Save").click()
    # Not `until`: it sleeps, and the requests of the page pass through this very process.
    expect(page.locator("#status")).to_have_text(f"Saved: {second.get_attribute('data-case')}")
    assert len(app.db.tables["practice_access"]) == 2
    picture(page, "practice")
    phone(page)
    computer(page)
    sign_in(page, student_id=STUDENT_A)
    page.goto("/index.html#dashboard")
    page.click(".cabinet-start-btn")
    expect(page.locator("#case-picker-list .case-card")).to_have_count(4)
    page.goto(f"/exam.html?case={app.case_id(CASE_IDS[1])}")
    expect(page.locator("[name=level]")).to_have_count(2)
    expect(page.locator("[name=level]").first).to_be_checked()
