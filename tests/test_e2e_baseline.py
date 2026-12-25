"""Main student and instructor journeys in a real browser, with fake AI and database."""
import json

import pytest
from playwright.sync_api import expect

from api.auth import STAFF_COOKIE
from conftest import ADMIN_A, CASE_IDS, PASSWORD, ROOT, STUDENT_A
from exam_ui import ask, expect_stage, field, next_stage, open_case, order, sign_in, start_case
from test_attempts import finish, start

NOT_AVAILABLE = "The information you requested is not available."


def case_data(case_id):
    return json.loads((ROOT / f"cases/{case_id}.json").read_text(encoding="utf-8"))["en"]


def test_student_journey(app, staff, page):
    token = staff.post("/api/admin/student-tokens", json={"student_ids": [STUDENT_A]}).json()["tokens"][0]["token"]
    page.goto("/")
    page.fill("#login-token", token)
    page.click("#token-btn")
    expect(page.locator("#cab-name")).to_have_text("STU-901")
    expect(page.locator("#cab-cases")).to_have_text("0")

    page.evaluate("startCase()")
    expect(page.locator(".case-card")).to_have_count(5)
    page.locator(".case-card").first.click()
    page.click("#instr-start-btn")
    expect_stage(page, "anamnesis")
    assert not any(slug in page.url for slug in CASE_IDS) and token not in page.url

    ask(page, "What brings you here?")
    expect(page.locator("#chatbody-anamnesis .msg.patient .bubble").first).to_have_text(case_data(CASE_IDS[0])["greeting"])
    next_stage(page, "anamnesis")
    expect_stage(page, "exam")
    order(page, "exam", ["vitals"])
    next_stage(page, "exam")
    field(page, "preliminary_diagnosis", "text").fill("My working hypothesis")
    next_stage(page, "preliminary_diagnosis")
    order(page, "labs", ["electrolytes", "troponin"])
    field(page, "labs", "task_answer").fill("My interpretation")
    next_stage(page, "labs")
    field(page, "final", "diagnosis").fill("My diagnosis")
    field(page, "final", "treatment_plan").fill("My plan")
    next_stage(page, "final")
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
    expect(page.locator("#rv-details")).to_contain_text("My interpretation")
    expect(page.locator("#rv-positive")).to_contain_text("asked about the main complaint")


def test_first_sign_in_requires_a_new_password(app, page):
    # An ID of its own: sign-ins are limited per ID, and the limit outlives a test.
    app.db.tables["students"][0].update(must_change_password=True, login="STU-903")
    page.goto("/")
    page.click("text=I have an ID and a password")
    page.fill("#login-id", "STU-903")
    page.fill("#login-password", PASSWORD)
    page.click("#login-btn")
    page.fill("#new-password", "new-pass-1")
    page.fill("#new-password2", "new-pass-1")
    page.click("#change-pass-btn")
    expect(page.locator("#cab-name")).to_have_text("STU-903")
    assert app.db.tables["students"][0]["must_change_password"] is False


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_every_result_of_the_case_is_shown_as_written(page, case_id):
    """Ordering the whole catalogue shows exactly the case data; everything else is 'not available'."""
    case = case_data(case_id)
    start_case(page, case_id)
    next_stage(page, "anamnesis")
    for stage in ("exam", "labs"):
        catalogue = page.evaluate("s => catalogueItems(s).map(i => [i.key, i.label])", stage)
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
                rows = [] if result.get("images") else [  # an image comes without its report
                    [r["k"], r["v"], r.get("r") or ""] for r in result.get("rows") or []]
                expected.append({"title": title, "rows": rows, "images": [(ROOT / i["src"]).read_bytes() for i in result.get("images") or []]})
            else:
                expected.append({"title": label, "rows": [["", NOT_AVAILABLE, ""]], "images": []})
        for card in shown:
            card["images"] = [page.request.get(src).body() for src in card["images"]]
        assert shown == expected
        assert set(case[stage]) <= {key for key, _ in catalogue}, "the case has results nobody can order"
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
    expect(page.locator("#instr-start-btn")).to_be_disabled()  # four minutes are not given out
    page.evaluate("setStageMinutes('final', 20)")
    assert page.evaluate(minutes) == [1, 3, 3, 6, 12]
    page.click("#timing-reset-btn")
    assert page.evaluate(minutes) == [5, 3, 3, 6, 8]
    expect(page.locator("#instr-start-btn")).to_be_enabled()


def test_non_english_text_is_stopped(app, page):
    start_case(page, CASE_IDS[0])
    page.fill("#chatinput-anamnesis", "Что вас беспокоит?")
    page.click("#chatsend-anamnesis")
    expect(page.locator(".lang-warning")).to_be_visible()
    assert app.groq.patient_requests == []
    next_stage(page, "anamnesis")
    next_stage(page, "exam")
    field(page, "preliminary_diagnosis", "text").fill("Диагноз")
    next_stage(page, "preliminary_diagnosis")
    expect_stage(page, "preliminary_diagnosis")


def test_ai_and_student_text_is_shown_as_text(app, page, staff):
    """Neither the reviewer's nor the student's words may become part of the page."""
    attack = "<img src=x id=injected onerror=alert(1)>"
    app.groq.evaluator_reply = json.dumps({"positive_points": [attack], "negative_points": [attack]})
    app.groq.patient_replies = [attack]
    start_case(page, CASE_IDS[0])
    ask(page, attack)
    for stage in ("anamnesis", "exam", "preliminary_diagnosis", "labs"):
        next_stage(page, stage)
    field(page, "final", "diagnosis").fill(attack)
    next_stage(page, "final")
    expect(page.locator("#res-positive .point-item")).to_have_text(f"✅ {attack}")
    expect(page.locator("#res-negative .point-item")).to_have_text(f"⚠️ {attack}")
    assert page.locator("#injected").count() == 0

    page.click("#res-back-btn")
    page.click(".cab-attempt")
    expect(page.locator("#rv-details")).to_contain_text(attack)
    assert page.locator("#injected").count() == 0

    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto("/admin.html")
    page.click(".student-row")
    page.click(".attempt-row")
    expect(page.locator("#at-details")).to_contain_text(attack)
    assert page.locator("#injected").count() == 0


def test_a_link_no_longer_signs_anybody_in(page):
    page.goto(f"/index.html?autologin=1&student_id={STUDENT_A}&name=STU-901")
    expect(page.locator("#login-token")).to_be_focused()
    expect(page.locator("#cabinet-screen")).to_be_hidden()
    page.goto("/exam.html?case=anything")
    page.wait_for_url("**/index.html")


def test_returning_on_a_shared_computer(page):
    sign_in(page)
    page.goto("/")
    expect(page.locator("#resume-name")).to_have_text("STU-901")
    page.click("text=Not me")
    expect(page.locator("#login-token")).to_be_focused()
    expect(page.locator("#resume-banner")).to_be_hidden()
    page.reload()
    expect(page.locator("#login-token")).to_be_focused()


def finish_quickly(page):
    start_case(page, CASE_IDS[0])
    for stage in ("anamnesis", "exam", "preliminary_diagnosis", "labs"):
        next_stage(page, stage)
    field(page, "final", "diagnosis").fill("My diagnosis")
    next_stage(page, "final")


def test_review_that_failed_can_be_opened_later(app, page):
    good, app.groq.evaluator_reply = app.groq.evaluator_reply, (503, {})
    finish_quickly(page)
    expect(page.locator("#res-negative")).to_contain_text("Your answers are saved")
    app.groq.evaluator_reply = good
    page.click("#res-back-btn")
    page.click(".cab-attempt")
    expect(page.locator("#rv-positive")).to_contain_text("asked about the main complaint")


def test_unsaved_answers_can_be_sent_again(app, page):
    start_case(page, CASE_IDS[0])
    for stage in ("anamnesis", "exam", "preliminary_diagnosis", "labs"):
        next_stage(page, stage)
    expect_stage(page, "final")
    app.db.fail_updates_of = {"attempts"}
    field(page, "final", "diagnosis").fill("My diagnosis")
    next_stage(page, "final")
    expect(page.locator("#cover-text")).to_contain_text("not saved yet")
    app.db.fail_updates_of = set()
    page.click("#cover-btn")
    expect(page.locator("#res-positive")).to_contain_text("asked about the main complaint")
    assert app.db.tables["attempts"][0]["diagnosis"] == "My diagnosis"


def open_admin(page, login="STU-901"):
    page.goto("/admin.html")
    page.fill("#li-login", "adm-91")
    page.fill("#li-password", PASSWORD)
    page.click("#li-btn")
    expect(page.locator(".student-name")).to_have_text([login])


def test_instructor_journey(app, api, student, page):
    app.db.tables["students"][0]["login"] = "STU-904"  # see test_first_sign_in_requires_a_new_password
    finish(student, start(app, student))
    student.post("/api/feedback", json={"message": "A <b>bug</b>", "page": "home"})
    open_admin(page, "STU-904")
    expect(page.locator("#fb-badge")).to_have_text("1")
    page.click("#navtab-feedback")
    expect(page.locator(".fb-item-msg")).to_have_text("A <b>bug</b>")
    page.click(".fb-resolve-btn")
    expect(page.locator(".fb-resolve-btn.done")).to_be_visible()

    page.click("#navtab-students")
    page.click(".student-row")
    accept = lambda d: d.accept()  # noqa: E731
    page.on("dialog", accept)
    page.click("#reset-pass-btn")
    temporary = page.locator("#reset-pass-result code").inner_text()
    assert api.post("/api/login", json={"login": "STU-904", "password": temporary}).status_code == 200

    page.click("#issue-token-btn")
    expect(page.locator("#reset-pass-result")).to_contain_text("Access token")
    token = page.locator("#reset-pass-result code").inner_text()
    expect(page.locator("#reset-pass-btn")).to_be_hidden()
    assert api.post("/api/login", json={"token": token}).status_code == 200
    page.click("#revoke-token-btn")
    expect(page.locator("#reset-pass-result")).to_have_text("Access revoked for STU-904.")
    assert api.get("/api/me").status_code == 401

    page.click(".attempt-row")
    expect(page.locator("#at-details")).to_contain_text("DIAGNOSIS-MARK")
    page.remove_listener("dialog", accept)
    page.once("dialog", lambda d: d.accept("Power cut"))
    page.click("#annul-btn")
    expect(page.locator("#at-date")).to_contain_text("Annulled: Power cut")
    expect(page.locator("#at-details")).to_contain_text("DIAGNOSIS-MARK")
    page.click("#at-back-attempts")
    expect(page.locator(".attempt-date")).to_contain_text("Annulled")
    page.click(".attempt-row")
    page.locator("#screen-attempt .logout-btn").click()
    expect(page.locator("#screen-login")).to_be_visible()
    page.reload()
    expect(page.locator("#screen-login")).to_be_visible()


def test_tokens_for_the_whole_class(app, api, page):
    open_admin(page)
    page.on("dialog", lambda d: d.accept())
    with page.expect_download() as download:
        page.click("#issue-all-btn")
    header, row = download.value.path().read_text(encoding="utf-8").splitlines()
    assert header == '"student_id","group","access_token","valid_until"'
    login, _, token, _ = (cell.strip('"') for cell in row.split(","))
    assert api.post("/api/login", json={"token": token}).json()["login"] == login == "STU-901"
    expect(page.locator("#issue-all-btn")).to_be_hidden()
    expect(page.locator("#issue-all-result")).to_contain_text("Tokens issued: 1.")
