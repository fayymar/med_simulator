"""How a student drives exam.html. When the pages or sign-in change, change this file, not the golden data."""
import re

from playwright.sync_api import Page, expect

from conftest import STUDENT_A


def open_case(page: Page, case_id: str):
    page.goto(f"/exam.html?student_id={STUDENT_A}&name=STU-901&case={case_id}")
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
        "n => !isLoading && document.querySelectorAll('#chatbody-anamnesis .msg:not(.student)').length === n",
        arg=before + 1)


def next_stage(page: Page, stage: str):
    page.click(f"#colcontent-{stage} .next-btn")


def order(page: Page, stage: str, keys=None):
    """Orders catalogue items by key; all of them when keys is None."""
    page.click(f"#colcontent-{stage} .green-btn")
    if keys is None:
        page.evaluate("document.querySelectorAll('.modal-checkbox').forEach(c => { c.checked = true; })")
    else:
        for key in keys:
            page.check(f".modal-checkbox[value='{key}']")
    page.click("#modal-confirm-btn")
