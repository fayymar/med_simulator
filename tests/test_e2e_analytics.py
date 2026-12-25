"""The analytics page in a browser: filters, the way from a figure to an attempt, files, a phone."""
import re

import openpyxl
from playwright.sync_api import expect

from api.auth import STAFF_COOKIE
from conftest import ADMIN_A, CASE_IDS, SUPER_ADMIN
from exam_ui import sign_in
from test_analytics import add, lesson  # noqa: F401 (a fixture)
from test_e2e_grading import ATTACK, fits, picture


def open_page(page, path="", admin=ADMIN_A):
    sign_in(page, STAFF_COOKIE, admin_id=admin)
    page.goto(f"/analytics.html{path}")
    expect(page.locator("#attempts")).to_be_visible()


def tile(page, name):
    return page.locator(".tile").filter(has_text=name)


def test_from_a_figure_to_its_attempt_and_back(app, page, lesson):  # noqa: F811
    open_page(page)
    expect(tile(page, "Students who began")).to_contain_text("4 of 5")
    expect(tile(page, "Average score")).to_contain_text("63.3")
    expect(tile(page, "Attempts passed")).to_contain_text("67%")
    expect(page.locator("#levels-mixed")).to_contain_text("Graded: Advanced 2, Easy 1.")
    expect(page.locator("#trend svg circle")).to_have_count(4)  # two points, each with a larger target
    page.locator("#trend g[tabindex]").first.focus()
    expect(page.locator(".tip")).to_have_text("1 Feb 2027: 80 (graded: 1)")
    picture(page, "analytics")
    page.get_by_role("button", name="Show the 2 attempts that missed: EXPECTED labs").click()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 2")
    expect(page.locator("#attempts")).to_contain_text("Only attempts that missed: EXPECTED labs")
    page.get_by_role("link", name=re.compile("Open the attempt of STU-912")).click()
    expect(page.locator("#at-title")).to_contain_text("Title of")
    page.go_back()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 2")
    page.get_by_role("button", name="Show all").click()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 7")


def test_filters_and_files(app, page, lesson):  # noqa: F811
    open_page(page)
    page.get_by_label("Group", exact=True).select_option("Group 1")
    expect(tile(page, "Students who began")).to_contain_text("2 of 2")
    page.get_by_label("Status of the attempts").select_option("Annulled")
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 1")
    expect(tile(page, "Students who began")).to_contain_text("2 of 2")  # the status does not change the figures
    page.reload()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 1")
    with page.expect_download() as saved:
        page.get_by_role("button", name="Download Excel").click()
    assert re.fullmatch(r"attempts-practice-[\d-]+\.xlsx", saved.value.suggested_filename)
    copy = f"{saved.value.path()}.xlsx"
    saved.value.save_as(copy)
    assert openpyxl.load_workbook(copy)["Attempts"].max_row == 2
    page.get_by_role("button", name="Clear the filters").click()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 1")  # the status is a filter of the list
    page.get_by_label("Mode").select_option("Exam")
    expect(page.locator("#empty")).to_have_text("There are no attempts for these filters.")


def test_several_versions_and_untrusted_texts(app, page, lesson):  # noqa: F811
    add(app, 30, lesson[0], 6, 100, slug=CASE_IDS[1], case_title=f"Second {ATTACK}")
    open_page(page)
    expect(page.locator("#mixed")).to_contain_text("2 case versions")
    expect(tile(page, "Average score")).to_have_count(0)
    expect(page.locator("#cases")).to_contain_text("63.3")
    page.locator("#cases").get_by_role("button", name=re.compile("Second <img")).click()
    expect(tile(page, "Average score")).to_contain_text("100")
    expect(page.locator("#injected")).to_have_count(0)


def test_sizes(app, page, lesson):  # noqa: F811
    open_page(page)
    for width in (320, 390, 768, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 800})
        assert fits(page), (width, page.evaluate("[...document.querySelectorAll('main *')].filter(e => !e.closest('.table') && e.getBoundingClientRect().right > innerWidth).map(e => e.outerHTML.slice(0, 90))"))
        if width == 390:
            picture(page, "analytics-phone")


def test_failure_and_super_admin(app, page, lesson):  # noqa: F811
    page.route("**/api/admin/analytics?*", lambda route: route.fulfill(status=503, json={"detail": "The database is not available."}))
    sign_in(page, STAFF_COOKIE, admin_id=SUPER_ADMIN)
    page.goto("/analytics.html")
    expect(page.get_by_role("alert")).to_have_text("The database is not available.")
    page.unroute("**/api/admin/analytics?*")
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#attempts h3")).to_have_text("Attempts: 8")
    expect(page.get_by_label("Organisation")).to_be_visible()
