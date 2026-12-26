"""The attempts and figures of the analytics page as files. No tokens, no texts written by students, no reasons of the staff."""
import csv
import io
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import xlsxwriter

from . import analytics, attempts as work, auth
from .analytics import LEVELS, STATES
from .authoring import STAGE_NAMES
from .cases import STAGES

RESULTS = ("met", "partial", "not_met", "not_applicable")


# ── Tables ───────────────────────────────────────────
def local(timestamp, zone: ZoneInfo):
    """A time without a zone, which is all a spreadsheet knows. The name of the zone is in the heading."""
    return work.parse(timestamp).astimezone(zone).replace(tzinfo=None, microsecond=0) if timestamp else None


def yes(value):
    return None if value is None else "yes" if value else "no"


def attempts_table(rows: list, zone: ZoneInfo) -> list:
    """A heading and one line for each attempt. An empty cell means that there is no such value; it is never a 0."""
    table = [["attempt_id", "student_id", "groups", "case", "case_version", "mode", "exam", "exam_attempt", "exam_case_number", "level",
              "level_rules_version", "status", f"started ({zone.key})", f"finished ({zone.key})", "time_used_seconds", "time_ran_out", "score", "pass_mark",
              "passed", "corrected_by_instructor", "ai_score", "critical_mistakes", "answers_missing", "image_descriptions_missing",
              *(f"{stage}_{name}" for stage in STAGES for name in ("score", "seconds", "seconds_allowed", "ended", "answers_missing"))]]
    for r in rows:
        exam, stages, scored = r["exam"] or {}, r["stages"], r["score"] is not None
        complete = bool(stages) and r["state"] != "in_progress"
        table.append([
            r["id"], r["login"], "; ".join(r["groups"]), r["title"], r["version"], r["mode"], exam.get("title"), exam.get("run"),
            exam.get("number"), LEVELS.get(r["difficulty"]), r["difficulty_version"], STATES[r["state"]], local(r["started_at"], zone), local(r["finished_at"], zone),
            r["duration_seconds"], yes(stages.get(STAGES[-1], {}).get("ended") == "timeout") if complete else None,
            r["score"], r["passing_threshold"], yes(r["passed"]), yes(r["corrected"]) if scored else None, r["total"],
            sum(c["critical"] for c in r["criteria"]) if scored else None,
            sum(len(s["missing"]) for s in stages.values()) if complete else None,
            sum(t["image"] and t["missing"] for t in r["tasks"]) if complete else None,
            *(value for s in STAGES for log in [stages.get(s, {})] for value in (
                r["scores"].get(s), round(log["seconds"]) if log else None, log.get("allocated"),
                {"completed": "by the student", "timeout": "time ran out", "annulled": "annulled"}.get(log.get("ended")),
                len(log["missing"]) if log else None))])
    return table


def cases_table(rows: list) -> list:
    table = [["case", "case_version", "students", "attempts", "finished", "graded", "average_score", "median_score", "lowest_score",
              "highest_score", "passed", "attempts_with_critical_mistakes"]]
    return table + [[c[k] for k in ("title", "version", "students", "attempts", "finished", "graded", "average", "median", "lowest",
                                    "highest", "passed", "with_critical")] for c in analytics.by_case(rows)]


def criteria_table(rows: list) -> list:
    table = [["case", "case_version", "criterion_id", "stage", "expected", "attempts_judged", *RESULTS, "critical_mistakes"]]
    for c in analytics.by_case(rows):
        made = [r for r in rows if c["version_id"] and r["version_id"] == c["version_id"]]
        table += [[c["title"], c["version"], k["id"], STAGE_NAMES[k["stage"]], k["expected"], k["of"], *(k[r] for r in RESULTS), k["critical"]]
                  for k in analytics.by_criterion(made)]
    return table


NOTES = [
    "Students are anonymous IDs.",
    "One line of the sheet Attempts is one attempt. An empty cell means that there is no such value; it is not a 0.",
    "score is the score in force; ai_score is what the AI gave before any correction by an instructor.",
    "Scores are comparable only inside one version of one case: every version has its own rubric. "
    "The same answers can score lower at a harder level, or by another version of the rules of the levels.",
    "Annulled attempts are listed in Attempts, but do not count in Cases and Criteria.",
    "Criteria shows how the AI judged each criterion. Instructors correct the scores of stages, not single criteria.",
    "Times are without pauses.",
]


# ── Files ────────────────────────────────────────────
# The start of a text, or a place where some spreadsheet would start a new cell, and then what makes a formula.
FORMULA = re.compile(r"""(^|[;,|\t\r\n])(?=[\s"']*[=+\-@])""")


def safe(value):
    """A text that starts like a formula would run in a spreadsheet, so an apostrophe goes before it.

    Where the decimal sign is a comma, Excel splits lines at semicolons and does not see the quotes of a cell
    in the middle of a line. So the apostrophe also goes after every separator inside a text.
    """
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return FORMULA.sub(r"\1'", value) if isinstance(value, str) else value


def to_csv(table: list) -> bytes:
    text = io.StringIO()
    csv.writer(text).writerows([safe(v) for v in line] for line in table)
    return text.getvalue().encode("utf-8-sig")  # with the mark Excel needs to read UTF-8


def to_xlsx(rows: list, zone: ZoneInfo, filters: list) -> bytes:
    """`filters`: [(name, value)] for the first sheet."""
    file = io.BytesIO()
    book = xlsxwriter.Workbook(file, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False})
    heading, moment = book.add_format({"bold": True, "bg_color": "#E8F1F6"}), book.add_format({"num_format": "yyyy-mm-dd hh:mm"})

    def add(name: str, table: list):
        sheet = book.add_worksheet(name)
        for n, line in enumerate(table):
            for column, value in enumerate(line):
                if isinstance(value, datetime):
                    sheet.write_datetime(n, column, value, moment)
                elif isinstance(value, (int, float)):
                    sheet.write_number(n, column, value)
                elif value not in (None, ""):
                    sheet.write_string(n, column, value, heading if n == 0 else None)
        return sheet
    about = add("About", [["Patient Simulator: attempts", None], ["Made", local(auth.now().isoformat(), zone)], ["Time zone", zone.key],
                          *filters, [], ["Notes"], *([note] for note in NOTES)])
    about.set_column(0, 0, 24)
    about.set_column(1, 1, 40)
    for name, table in (("Attempts", attempts_table(rows, zone)), ("Cases", cases_table(rows)), ("Criteria", criteria_table(rows))):
        sheet = add(name, table)
        sheet.freeze_panes(1, 2)
        sheet.autofilter(0, 0, max(1, len(table) - 1), len(table[0]) - 1)
        for column, title in enumerate(table[0]):
            sheet.set_column(column, column, {"attempt_id": 14, "case": 40, "expected": 60}.get(title, max(10, min(24, len(title) + 2))))
    book.close()
    return file.getvalue()
