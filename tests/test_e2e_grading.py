"""Scores in a browser: what the student sees, how an instructor corrects them."""
import os
import time

from playwright.sync_api import expect

from api.auth import STAFF_COOKIE
from conftest import ADMIN_A
from exam_ui import field, next_stage, order, sign_in, start_case
from rubric_tools import CT_IMAGE, SLUG, attempt, criterion, graded, grader, rubric, set_rubric, until

RUBRIC = rubric(criterion("labs", task_id="task_answer"), criterion("labs", "ct", image=CT_IMAGE, partial_credit="Half"),
                criterion("final", task_id="diagnosis"), criterion("final", "plan", task_id="treatment_plan", critical=True))
ATTACK = "<img src=x id=injected onerror=alert(1)>"


def take_case(page):
    start_case(page, SLUG)
    for stage in ("anamnesis", "exam", "preliminary_diagnosis"):
        next_stage(page, stage)
    order(page, "labs", ["adrenal_ct"])
    next_stage(page, "labs")
    field(page, "final", "diagnosis").fill(f"A diagnosis {ATTACK}")
    next_stage(page, "final")


def fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def picture(page, name):
    """For people: SCREENSHOTS=folder saves the screens."""
    if folder := os.environ.get("SCREENSHOTS"):
        page.screenshot(path=f"{folder}/{name}.png", full_page=True)


def test_scores_from_the_exam_to_a_correction(app, page):
    set_rubric(app, SLUG, RUBRIC)
    app.groq.evaluator_reply = grader({"c_labs_ct": {"points": 2, "feedback": f"Half {ATTACK}"},
                                       "c_final_plan": {"points": 0, "evidence": [], "feedback": "You gave no plan."}})
    take_case(page)
    expect(page.locator("#res-grade .grade-total")).to_contain_text("78.8 / 100")
    expect(page.locator("#res-grade .grade-verdict")).to_have_text("Passed")
    expect(page.locator("#res-grade [data-stage=labs]")).to_contain_text("75")
    expect(page.locator("#res-grade .grade-critical")).to_contain_text("You gave no plan. Expected: EXPECTED final plan")
    expect(page.locator("#res-negative .point-item")).to_have_count(2)
    page.click("#res-more summary >> text=Investigations")
    expect(page.locator("#res-more [data-criterion=c_labs_ct]")).to_contain_text("2 of 4")
    assert "WHY" not in page.content() and page.locator("#injected").count() == 0
    picture(page, "student-result")
    page.set_viewport_size({"width": 375, "height": 800})
    assert fits(page)
    picture(page, "student-result-phone")
    page.set_viewport_size({"width": 1440, "height": 900})

    page.click("#res-back-btn")
    expect(page.locator(".cab-attempt-score")).to_have_text("78.8 / 100 · Passed")

    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto("/admin.html")
    page.click(".student-row")
    expect(page.locator(".attempt-score")).to_have_text("78.8 / 100 · Passed")
    page.click(".attempt-row")
    page.click("text=Correct the scores")
    page.fill("[name=score-final]", "0")
    page.fill("[name=comment-final]", f"Where is the plan? {ATTACK}")
    page.click("text=Save the correction")
    assert app.db.tables["grade_revisions"] == []  # the browser asks for the reason first
    page.fill("[name=reason]", "No plan at all")
    picture(page, "instructor-correction")
    page.click("text=Save the correction")
    expect(page.locator("#at-grade .grade-total")).to_contain_text("63.8 / 100")
    expect(page.locator(".grade-revision")).to_contain_text("78.8 → 63.8")
    expect(page.locator(".grade-revision")).to_contain_text("ADM-91")
    picture(page, "instructor-corrected")
    page.set_viewport_size({"width": 375, "height": 800})
    page.click("text=Correct the scores")
    assert fits(page) and page.locator("#injected").count() == 0

    page.goto("/#dashboard")
    page.click(".cab-attempt")
    expect(page.locator("#rv-grade .grade-total")).to_contain_text("63.8 / 100")
    expect(page.locator("#rv-grade")).to_contain_text("Corrected by an instructor")
    expect(page.locator("#rv-grade [data-stage=final]")).to_contain_text("Where is the plan?")
    assert "No plan at all" not in page.content() and fits(page)


def test_an_instructor_asks_for_a_failed_review_again(app, page):
    set_rubric(app, SLUG, RUBRIC)
    app.groq.evaluator_reply = (503, {})
    take_case(page)
    expect(page.locator("#res-negative")).to_contain_text("Your answers are saved")
    expect(page.locator("#res-grade")).to_be_empty()
    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto("/admin.html")
    expect(page.locator(".student-meta")).to_contain_text("reviews that failed: 1")
    page.click(".student-row")
    page.click(".attempt-row")
    expect(page.locator("#at-grading")).to_contain_text("tries: 3")
    app.groq.evaluator_reply = grader()
    page.click("#review-again-btn")
    until(lambda: attempt(app)["status"] == "completed")
    page.click("#at-back-attempts")
    page.click(".attempt-row")
    expect(page.locator("#at-grade .grade-total")).to_contain_text("100 / 100")


def test_a_slow_evaluation_does_not_hold_the_student(app, page):
    """The page says that the work is saved, offers the dashboard, and shows the result when it comes."""
    set_rubric(app, SLUG, RUBRIC)
    done = grader()

    def slow(body):
        time.sleep(11)  # the server answers `pending` after 8 seconds, see conftest.py
        return done(body)
    app.groq.evaluator_reply = slow
    take_case(page)
    expect(page.locator("#cover-title")).to_have_text("Your work is saved", timeout=12_000)
    expect(page.locator("#cover-btn")).to_be_visible()
    expect(page.locator("#res-grade .grade-total")).to_contain_text("100 / 100", timeout=12_000)
    assert len(app.groq.evaluator_requests) == 1


def test_instructor_sees_the_images_and_results_next_to_the_answers(app, page):
    start_case(page, SLUG)
    next_stage(page, "anamnesis")
    order(page, "exam", ["vitals"])
    for stage in ("exam", "preliminary_diagnosis"):
        next_stage(page, stage)
    order(page, "labs", ["adrenal_ct", "electrolytes", "troponin"])
    page.locator("#colcontent-labs .image-task textarea").fill(f"A round shadow {ATTACK}")
    next_stage(page, "labs")
    next_stage(page, "final")
    correct = page.locator(".grade-diagnosis")
    expect(page.locator("#res-grade").locator(correct)).to_contain_text("Correct diagnosis:")
    picture(page, "student-diagnosis")
    page.click("#res-back-btn")
    page.click(".cab-attempt")
    expect(page.locator("#rv-grade").locator(correct)).to_contain_text("Correct diagnosis:")

    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto("/admin.html")
    page.click(".student-row")
    page.click(".attempt-row")
    expect(page.locator("#at-grade").locator(correct)).to_contain_text("Correct diagnosis:")
    results = page.locator("#at-details .rv-result")
    expect(results).to_have_count(4)
    ct = results.filter(has=page.locator("img"))
    expect(ct).to_contain_text(f"A round shadow {ATTACK}")
    expect(ct.locator(".rv-report")).to_contain_text("the student did not see it")
    ct.scroll_into_view_if_needed()
    expect(ct.locator("img")).to_have_js_property("complete", True)
    assert ct.locator("img").evaluate("img => img.naturalWidth") > 0
    expect(page.locator("#at-details")).to_contain_text("The information you requested is not available.")
    # The description stands next to the image only, not a second time in the list of answers.
    assert page.locator("#at-details").inner_text().count("A round shadow") == 1
    assert page.locator("#injected").count() == 0
    picture(page, "instructor-images")
    with page.expect_popup() as opened:
        ct.locator("a").click()
    assert "/api/admin/attempts/" in opened.value.url
    page.set_viewport_size({"width": 375, "height": 800})
    assert fits(page)
    picture(page, "instructor-images-phone")


def test_staff_pages_on_a_small_touch_screen(app, student, _browser):
    """Fields that do not make an iPhone zoom in, buttons beside each other, whole words."""
    graded(app, student, RUBRIC)
    context = _browser.new_context(base_url=app.url, viewport={"width": 320, "height": 568}, has_touch=True, is_mobile=True)
    page = context.new_page()
    page.app = app
    page.goto("/admin.html")
    small = """[...document.querySelectorAll('input:not([type=checkbox]):not([type=file]), textarea, select')]
        .filter(e => e.offsetWidth && parseFloat(getComputedStyle(e).fontSize) < 16).length"""
    assert page.evaluate(small) == 0
    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.reload()
    expect(page.locator("#at-logout1")).to_be_visible()
    first, second = page.locator("#password-link").bounding_box(), page.locator("#at-logout1").bounding_box()
    assert second["y"] >= first["y"] + first["height"] or second["x"] >= first["x"] + first["width"]
    page.goto("/password.html")
    assert page.evaluate(small) == 0
    page.goto(f"/admin.html#attempt={attempt(app)['id']}")
    page.reload()
    name = page.locator(".grade-stage-head span:first-child", has_text="Investigations")
    expect(name).to_be_visible()
    one_line = page.locator(".grade-stage-head span:first-child", has_text="History").bounding_box()["height"]
    assert name.bounding_box()["height"] == one_line
    context.close()
