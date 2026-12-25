"""How a student drives exam.html. When the pages or sign-in change, change this file, not the golden data."""
import re

from playwright.sync_api import Page, expect

from api.auth import STUDENT_COOKIE
from conftest import STUDENT_A, add_session


def sign_in(page: Page, cookie=STUDENT_COOKIE, **owner):
    """Gives the browser a session, by default of student A."""
    secret = add_session(page.app, **(owner or {"student_id": STUDENT_A}))
    page.context.add_cookies([{"name": cookie, "value": secret, "url": page.app.url}])


def open_case(page: Page, case_id: str):
    """case_id is the name of the case file."""
    sign_in(page)
    page.goto(f"/exam.html?case={page.app.case_id(case_id)}")
    expect(page.locator("#instr-start-btn")).to_be_enabled()


def start_case(page: Page, case_id: str):
    open_case(page, case_id)
    page.click("#instr-start-btn")
    expect_stage(page, "anamnesis")


def expect_stage(page: Page, stage: str):
    expect(page.locator(f"#col-{stage}")).to_have_class(re.compile(r"\bactive\b"))


def ask(page: Page, question: str):
    """Sends one question and waits until the page is ready for the next one."""
    answers = page.locator("#chatbody-anamnesis .msg:not(.student)")
    before = answers.count()
    page.fill("#chatinput-anamnesis", question)
    page.click("#chatsend-anamnesis")
    # The typing indicator is a message too, so wait for it to go and for the answer to stay.
    page.wait_for_function(
        "n => !isLoading && document.querySelectorAll('#chatbody-anamnesis .msg:not(.student)').length >= n",
        arg=before + 1)


def field(page: Page, stage: str, task: str = "summary"):
    """The text field of a written answer."""
    return page.locator(f"#answer-{stage}-{task}")


def show(page: Page, stage: str, pane: str):
    """On a phone only one part of a stage is on the screen; on a computer there is nothing to do."""
    tab = page.locator(f"#col-{stage} [data-tab='{pane}']")
    if tab.count() and tab.is_visible():
        tab.click()


def next_stage(page: Page, stage: str):
    """Fills in the answers that are still empty and leaves the stage."""
    expect_stage(page, stage)
    show(page, stage, "summary" if stage == "anamnesis" else "answers")
    for answer in page.locator(f"#colcontent-{stage} .col-textarea").all():
        if not answer.input_value():
            answer.fill("My notes")
    page.click(f"#colcontent-{stage} .next-btn")


def order(page: Page, stage: str, keys=None):
    """Orders catalogue items by key; all of them when keys is None."""
    expect_stage(page, stage)
    show(page, stage, "order")
    page.fill(f"#search-{stage}", "")
    page.evaluate("""([stage, keys]) => document.querySelectorAll(`#catalogue-${stage} input`).forEach(box => {
        if (!keys || keys.includes(box.value)) box.click(); })""", [stage, keys])
    page.click(f"#order-btn-{stage}")
    expect(page.locator(f"#order-btn-{stage}")).to_have_text("Select items to order")


def cards(page: Page, stage: str):
    return page.locator(f"#groupresults-{stage} > .result-card")
