"""Known problems of the current version, recorded as they are today.

These tests pass while the problem EXISTS. They are not a description of the
wanted behaviour. When a phase closes a gap, its test fails: replace it with one
that checks the correct behaviour. Numbers refer to the audit table in the handoff (A10).
"""
from conftest import CASE_IDS
from exam_ui import expect_stage, next_stage, start_case


def test_r08_stages_can_be_left_empty(page):
    start_case(page, CASE_IDS[0])
    for stage, following in [("anamnesis", "exam"), ("exam", "preliminary_diagnosis"),
                             ("preliminary_diagnosis", "labs"), ("labs", "final")]:
        next_stage(page, stage)
        expect_stage(page, following)


def test_r08_unsent_text_is_lost_when_time_runs_out(app, page):
    page.clock.install()
    start_case(page, CASE_IDS[0])
    next_stage(page, "anamnesis")
    next_stage(page, "exam")
    page.fill("#prelim-text", "Typed but not submitted")
    page.clock.run_for(3 * 60 * 1000)
    expect_stage(page, "labs")
    assert page.evaluate("blockData.preliminary_diagnosis.text") == ""
