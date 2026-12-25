"""Time, autosave and coming back to a case, in a real browser."""
import re

from playwright.sync_api import expect

from conftest import CASE_IDS
from exam_ui import ask, expect_stage, field, next_stage, open_case, order, sign_in, start_case
from test_attempt_clock import OTHER_PAGE, pass_time, reopen, saved
from test_attempts import make_old


def status(page):
    return page.locator("#save-status")


def time_out(app, page, seconds):
    """Lets time pass on the server and for the page, which counts down by its own clock."""
    pass_time(app, seconds)
    page.evaluate("syncClock()")


def test_stage_needs_every_answer(app, page):
    start_case(page, CASE_IDS[0])
    expect(page.locator(".history-reminder")).to_have_text(
        "Please ensure you’ve got all non-clinical information before you move further, "
        "as you will need it for a non-clinical diagnosis.")
    page.click("#colcontent-anamnesis .next-btn")
    expect(page.locator(".unanswered-note")).to_be_visible()
    expect(field(page, "anamnesis")).to_be_focused()
    field(page, "anamnesis").fill("  \n ")
    page.click("#colcontent-anamnesis .next-btn")
    expect(page.locator(".unanswered-note")).to_be_visible()
    expect_stage(page, "anamnesis")
    field(page, "anamnesis").fill("Summary")
    expect(page.locator(".unanswered-note")).to_have_count(0)
    page.click("#colcontent-anamnesis .next-btn")
    expect_stage(page, "exam")
    expect(field(page, "anamnesis")).to_be_disabled()


def test_text_is_saved_when_time_runs_out(app, page):
    start_case(page, CASE_IDS[0])
    field(page, "anamnesis").fill("Typed but not submitted")
    pass_time(app, 298)
    page.evaluate("syncClock()")
    expect_stage(page, "exam")
    expect(page.locator("#notice")).to_contain_text("ran out")
    assert saved(app)["answers"]["anamnesis"]["summary"] == "Typed but not submitted"
    assert saved(app)["stage_log"]["anamnesis"] == {"seconds": 300, "ended": "timeout", "missing": []}


def test_the_whole_case_runs_out_stage_by_stage(app, page):
    start_case(page, CASE_IDS[0])
    for stage, seconds in [("anamnesis", 300), ("exam", 180), ("preliminary_diagnosis", 180), ("labs", 360), ("final", 480)]:
        expect_stage(page, stage)
        time_out(app, page, seconds)
    expect(page.locator("#screen-results")).to_be_visible()
    assert (saved(app)["status"], saved(app)["duration_seconds"]) == ("completed", 1500)
    assert saved(app)["blocks"]["final"]["missing"] == ["diagnosis", "non_clinical_diagnosis", "treatment_plan"]


def test_saved_time_is_shown_in_the_next_stage(app, page):
    start_case(page, CASE_IDS[0])
    time_out(app, page, 180)
    next_stage(page, "anamnesis")
    expect(page.locator("#coltimer-exam")).to_have_text(re.compile(r"^(5:00|4:5\d)$"))
    expect(page.locator("#total-time")).to_have_text(re.compile(r"(22:00|21:5\d)$"))


def test_changing_the_computer_clock_gives_no_time(app, page):
    page.clock.install()
    start_case(page, CASE_IDS[0])
    page.clock.set_system_time("2020-01-01T00:00:00Z")
    page.clock.run_for(10_000)
    expect(page.locator("#coltimer-anamnesis")).to_have_text(re.compile(r"^4:(4|50)"))


def test_reload_goes_on_from_the_same_place(app, page):
    start_case(page, CASE_IDS[0])
    app.groq.patient_replies = ["It hurts here"]
    ask(page, "Where does it hurt?")
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    order(page, "exam", ["vitals", "gcs"])
    field(page, "exam").fill("Autosaved draft")
    expect(status(page)).to_have_text("Saved")
    assert saved(app)["answers"]["exam"]["summary"] == "Autosaved draft"
    cards = page.locator("#groupresults-exam > .result-card").all_inner_texts()

    page.reload()
    expect_stage(page, "exam")
    expect(field(page, "exam")).to_have_value("Autosaved draft")
    expect(page.locator("#chatbody-anamnesis .bubble").last).to_have_text("It hurts here")
    assert page.locator("#groupresults-exam > .result-card").all_inner_texts() == cards
    page.click("#colcontent-exam .green-btn")
    expect(page.locator(".modal-checkbox[value='vitals']")).to_be_disabled()
    page.click(".catalog-modal-close")
    assert len(app.db.tables["attempts"]) == 1

    page.goto("/index.html")
    page.evaluate("showCabinet('STU-901')")
    expect(page.locator(".unfinished")).to_contain_text("min left")
    page.click(".unfinished")
    expect_stage(page, "exam")


def test_text_typed_offline_survives_a_reload(app, page):
    start_case(page, CASE_IDS[0])
    page.context.set_offline(True)
    field(page, "anamnesis").fill("Typed offline")
    expect(status(page)).to_contain_text("Offline")
    assert saved(app)["answers"] == {}
    page.context.set_offline(False)
    # Reloaded before the page has tried again.
    page.reload()
    expect(field(page, "anamnesis")).to_have_value("Typed offline")
    expect(status(page)).to_have_text("Saved")
    assert saved(app)["answers"]["anamnesis"]["summary"] == "Typed offline"
    assert page.evaluate("localStorage.length") == 0


def test_text_that_arrives_too_late_is_not_shown_as_saved(app, page):
    start_case(page, CASE_IDS[0])
    page.context.set_offline(True)
    field(page, "anamnesis").fill("Too late")
    expect(status(page)).to_contain_text("Offline")
    pass_time(app, 400)
    page.context.set_offline(False)
    expect_stage(page, "exam")
    expect(page.locator("#notice")).to_contain_text("was not counted")
    expect(field(page, "anamnesis")).to_have_value("")
    assert page.evaluate("localStorage.length") == 0


def test_server_errors_do_not_lose_text(app, page):
    start_case(page, CASE_IDS[0])
    app.db.fail_updates_of = {"attempts"}
    field(page, "anamnesis").fill("Kept")
    expect(status(page)).to_contain_text("Kept on this device")
    page.click("#colcontent-anamnesis .next-btn")
    expect(page.locator("#cover-text")).to_contain_text("not saved yet")
    app.db.fail_updates_of = set()
    page.click("#cover-btn")
    expect_stage(page, "exam")
    assert saved(app)["answers"]["anamnesis"]["summary"] == "Kept"


def test_pause(app, page):
    start_case(page, CASE_IDS[0])
    field(page, "anamnesis").fill("Before the break")
    page.click("#pause-btn")
    expect(page.locator("#cover-title")).to_have_text("The case is paused")
    assert saved(app)["clock_started_at"] is None
    assert saved(app)["answers"]["anamnesis"]["summary"] == "Before the break"
    page.reload()
    expect(page.locator("#cover-title")).to_have_text("The case is paused")
    pass_time(app, 10_000)
    page.click("#cover-btn")
    expect(page.locator("#cover")).to_be_hidden()
    expect(page.locator("#coltimer-anamnesis")).to_have_text(re.compile("^4:"))
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")


def test_exam_mode_has_no_pause(app, page):
    start_case(page, CASE_IDS[0])
    saved(app)["mode"] = "exam"
    page.reload()
    expect_stage(page, "anamnesis")
    expect(page.locator("#pause-btn")).to_be_hidden()


def test_the_case_opened_elsewhere(app, page, student):
    start_case(page, CASE_IDS[0])
    reopen(student, saved(app)["id"], OTHER_PAGE)
    field(page, "anamnesis").fill("Typed in the first tab")
    expect(page.locator("#cover-title")).to_have_text("Open in another tab")
    page.click("#cover-btn")
    expect(page.locator("#cover")).to_be_hidden()
    expect(field(page, "anamnesis")).to_have_value("Typed in the first tab")
    expect(status(page)).to_have_text("Saved")
    assert saved(app)["answers"]["anamnesis"]["summary"] == "Typed in the first tab"


def test_opening_a_case_again_goes_on_with_it(app, page):
    start_case(page, CASE_IDS[0])
    page.goto(f"/exam.html?case={app.case_id(CASE_IDS[0])}")
    expect_stage(page, "anamnesis")
    assert len(app.db.tables["attempts"]) == 1


def test_question_asked_offline_survives_a_reload(app, page):
    start_case(page, CASE_IDS[0])
    page.context.set_offline(True)
    ask(page, "Can you hear me?")
    page.context.set_offline(False)
    page.reload()
    expect(page.locator("#chatbody-anamnesis .msg.student .bubble")).to_have_text("Can you hear me?")
    ask(page, "And now?")
    [request] = app.groq.patient_requests
    assert [m["content"] for m in request["body"]["messages"][2:]] == ["Can you hear me?", "And now?"]


def test_an_attempt_from_the_previous_version_leads_home(app, page):
    start_case(page, CASE_IDS[0])
    make_old(app, saved(app)["id"])
    page.reload()
    page.wait_for_url("**/index.html**")


def test_signing_out_removes_unsent_text(app, page):
    sign_in(page)
    page.goto("/index.html")
    page.evaluate("""() => { localStorage.setItem('medsim-draft:1', '{"login":"STU-901"}');
                             localStorage.setItem('medsim-draft:2', '{"login":"STU-999"}'); showCabinet('STU-901'); }""")
    assert page.evaluate("Object.keys(localStorage)") == ["medsim-draft:1"]
    with page.expect_navigation():
        page.evaluate("cabinetLogout()")
    assert page.evaluate("localStorage.length") == 0


def test_a_whole_case_on_a_phone(app, page):
    """Only the current stage is on the screen; nothing may move away under the finger."""
    page.set_viewport_size({"width": 390, "height": 844})
    start_case(page, CASE_IDS[0])
    ask(page, "First question?")
    ask(page, "Second question?")
    for stage in ("anamnesis", "exam", "preliminary_diagnosis", "labs", "final"):
        next_stage(page, stage)
    expect(page.locator("#screen-results")).to_be_visible()
    assert len(app.groq.patient_requests) == 2
