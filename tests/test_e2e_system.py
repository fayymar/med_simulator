"""The pages of the super admin and the change of a password in a browser."""
from playwright.sync_api import expect

from api.auth import STAFF_COOKIE
from conftest import ADMIN_A, PASSWORD, SUPER_ADMIN
from exam_ui import sign_in
from test_e2e_grading import fits, picture


def open_tab(page, name=""):
    sign_in(page, STAFF_COOKIE, admin_id=SUPER_ADMIN)
    page.goto(f"/system.html#{name}")
    expect(page.locator("nav [aria-current]")).to_be_visible()


def test_from_a_new_organisation_to_its_instructor(app, page):
    open_tab(page, "organisations")
    page.get_by_role("button", name="Add an organisation").click()
    page.get_by_label("Name").fill("<b>Medical School</b>")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.locator("main")).to_contain_text("<b>Medical School</b>")
    picture(page, "organisations")
    page.get_by_role("link", name="Instructors").click()
    page.get_by_role("button", name="Add an instructor").click()
    page.get_by_label("Organisation").select_option("<b>Medical School</b>")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.locator("dialog h2")).to_have_text("Temporary password for ADM-93")
    password = page.locator("dialog code").inner_text()
    page.get_by_role("button", name="Close").click()
    expect(page.get_by_role("row", name="ADM-93")).to_contain_text("Temporary password")
    expect(page.get_by_role("row", name="ADM-90").get_by_role("button")).to_have_count(0)
    picture(page, "instructors")

    page.context.clear_cookies()
    page.goto("/admin.html")
    page.fill("#li-login", "adm-93")
    page.fill("#li-password", password)
    page.click("#li-btn")
    expect(page.get_by_label("Instructor ID")).to_have_value("ADM-93")
    page.get_by_label("Present password").fill(password)
    page.get_by_label("New password", exact=False).first.fill("a-longer-password")
    page.get_by_label("New password again").fill("another-password")
    page.get_by_role("button", name="Change password").click()
    expect(page.get_by_role("alert")).to_have_text("The new passwords are not the same")
    picture(page, "change-password")
    page.get_by_label("New password again").fill("a-longer-password")
    page.get_by_role("button", name="Change password").click()
    expect(page.locator("#dash-who")).to_have_text("ADM-93")
    expect(page.locator("#nav-system")).to_be_hidden()


def test_reset_and_switch_off(app, page):
    open_tab(page, "instructors")
    person = page.get_by_role("row", name="ADM-91")
    person.get_by_role("button", name="Reset password").click()
    page.get_by_role("button", name="Cancel").click()
    assert app.db.tables["audit_log"] == []
    person.get_by_role("button", name="Reset password").click()
    page.get_by_role("button", name="Reset", exact=True).click()
    expect(page.locator("dialog h2")).to_have_text("Temporary password for ADM-91")
    page.get_by_role("button", name="Close").click()
    person.get_by_role("button", name="Switch off").click()
    page.locator("dialog").get_by_role("button", name="Switch off").click()
    expect(person).to_contain_text("Switched off")
    person.get_by_role("button", name="Switch on").click()
    expect(person.get_by_role("button", name="Switch off")).to_be_visible()


def test_settings_and_the_log(app, page):
    open_tab(page, "settings")
    page.get_by_label("Access tokens of students").fill("0")
    page.get_by_role("button", name="Save").click()  # the browser refuses it
    page.get_by_label("Access tokens of students").fill("90")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#status")).to_have_text("Saved")
    expect(page.get_by_label("Access tokens of students")).to_have_value("90")
    picture(page, "settings")
    app.db._insert("audit_log", [{"admin_id": ADMIN_A, "organization_id": None, "action": "group_created", "details": {"group": f"G{n}"}}
                                 for n in range(60)])
    page.get_by_role("link", name="Log of actions").click()
    expect(page.locator("tr")).to_have_count(51)
    page.get_by_role("button", name="Show earlier entries").click()
    expect(page.locator("tr")).to_have_count(62)
    expect(page.get_by_role("button", name="Show earlier entries")).to_be_hidden()
    expect(page.locator("tr").last).to_contain_text("student token days: before 180, after 90")
    page.get_by_label("Person").select_option("ADM-90")
    expect(page.locator("tr")).to_have_count(2)
    page.get_by_label("From").fill("2020-01-01")
    page.get_by_label("To").fill("2020-01-02")
    expect(page.locator("main")).to_contain_text("No entries.")
    page.get_by_label("Person").select_option("All")
    page.get_by_label("To").fill("")
    expect(page.locator("tr")).to_have_count(51)
    picture(page, "log")
    page.set_viewport_size({"width": 375, "height": 800})
    assert fits(page)


def test_links_for_each_role(app, page):
    sign_in(page, STAFF_COOKIE, admin_id=ADMIN_A)
    page.goto("/admin.html")
    expect(page.locator("#dash-who")).to_have_text("ADM-91")
    expect(page.locator("#nav-system")).to_be_hidden()
    page.goto("/system.html")
    expect(page.locator("main")).to_contain_text("Only a super admin can do this")
    page.goto("/admin.html")
    page.get_by_role("link", name="Change password").click()
    page.get_by_label("Present password").fill("wrong")
    page.get_by_label("New password", exact=False).first.fill("a-longer-password")
    page.get_by_label("New password again").fill("a-longer-password")
    page.get_by_role("button", name="Change password").click()
    expect(page.get_by_role("alert")).to_have_text("Wrong ID or password")
    page.get_by_label("Present password").fill(PASSWORD)
    page.get_by_role("button", name="Change password").click()
    expect(page.locator("#dash-who")).to_have_text("ADM-91")
    page.context.clear_cookies()
    sign_in(page, STAFF_COOKIE, admin_id=SUPER_ADMIN)
    page.goto("/admin.html")
    page.get_by_role("link", name="Administration").click()
    expect(page.locator("main")).to_contain_text("Instructors")
