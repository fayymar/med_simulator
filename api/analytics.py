"""Figures about attempts for the staff: what they count, and over which attempts.

`load` turns the attempts that match the filters into small facts, `summary` counts them. The definitions are in
docs/architecture.md, "Analytics". Three rules everywhere:

- a figure comes with the number of attempts or students it is made of;
- an attempt that is annulled, unfinished, not evaluated yet or without a rubric is counted as such, never as a 0;
- scores are averaged only inside one version of one case and one mode, because each version has its own rubric.
"""
from collections import Counter
from datetime import datetime, timedelta
from fractions import Fraction
from statistics import median
from zoneinfo import ZoneInfo

from . import attempts as work, auth, cases, db, exams, grading
from .authoring import STAGE_NAMES, TASK_ID
from .cases import STAGES
from .scoring import exact, rounded

PAGE = 200  # an evaluation has some 20 KB, so fewer rows at once than usual
LEVELS = {"easy": "Easy", "intermediate": "Intermediate", "advanced": "Advanced"}
STATES = {"in_progress": "In progress", "submitted": "Being evaluated", "failed": "Evaluation failed", "review": "Not published",
          "published": "Published", "completed": "Completed", "voided": "Annulled"}
FINISHED = ("submitted", "failed", "review", "published", "completed")

COLUMNS = ",".join((
    "id,student_id,case_title,case_version_id,mode,difficulty,difficulty_version,status,started_at,finished_at,voided_at,published_at,duration_seconds",
    "score,passed,allocation,stage,active_seconds,clock_started_at,stage_log,exam_run_id,exam_case_id",
    *(f"{name}:evaluation->{name}" for name in ("scores", "total", "weights", "passing_threshold", "criteria")),
    *(f"{stage}_tasks:blocks->{stage}->tasks" for stage in STAGES)))


# ── Loading ──────────────────────────────────────────
def facts(a: dict, job_state) -> dict:
    """What the figures need of an attempt. `criteria` and `total` are the AI's; `score` and `scores` are in force."""
    if a["voided_at"]:
        state = "voided"
    elif a["mode"] == "practice" and a["status"] == "completed":
        state = "completed"  # its student sees the result at once
    else:
        state = exams.attempt_state(a, job_state)
        state = "submitted" if state == "processing" else state
    log = a["stage_log"] or {}
    return {
        **{k: a[k] for k in ("id", "student_id", "mode", "difficulty", "difficulty_version", "started_at", "finished_at", "duration_seconds",
                             "passed", "exam_run_id", "exam_case_id", "weights", "passing_threshold", "total")},
        "title": a["case_title"] or "Case", "version_id": a["case_version_id"], "state": state,
        "score": None if a["score"] is None else float(a["score"]), "scores": a["scores"] or {}, "corrected": False,
        "stages": {s: {**log[s], "allocated": (a["allocation"] or {}).get(s)} for s in STAGES if s in log},
        "tasks": [{"stage": s, "id": t["id"], "label": t["label"], "image": "image" in t, "optional": bool(t.get("optional")),
                   "missing": t["id"] in log.get(s, {}).get("missing", [])} for s in STAGES for t in a[f"{s}_tasks"] or []],
        "criteria": [{k: c[k] for k in ("id", "stage", "expected", "result", "critical")} for c in a["criteria"] or []]}


async def load(filters: dict, among: tuple = None, group_of: dict = None) -> list:
    """The facts of the attempts that match these database filters, newest first.

    `among`: (column, IDs) for a list too long for one address. `group_of`: {student ID: [names of groups]}.
    """
    if among:
        column, values = among[0], sorted(among[1])
        parts = [{**filters, column: db.is_in(values[i:i + 100])} for i in range(0, len(values), 100)]
    else:
        parts = [filters]
    rows = {}  # by ID: a row can come twice if others are added between two pages
    for part in parts:
        async for page in db.pages("attempts", COLUMNS, PAGE, **part):
            jobs = {j["attempt_id"]: j["state"] for j in await db.select_in(
                "grading_jobs", "attempt_id", [a["id"] for a in page if a["status"] == "submitted"], "attempt_id,state")}
            # Unfinished attempts from before phase 2 have no clock and never end.
            rows.update({a["id"]: facts(a, jobs.get(a["id"])) for a in page if a["status"] != "in_progress" or work.has_clock(a)})
    rows = sorted(rows.values(), key=lambda r: (r["started_at"], r["id"]), reverse=True)
    scored = {r["id"]: r for r in rows if r["score"] is not None}
    for c in await db.select_in("grade_revisions", "attempt_id", scored, "attempt_id,number,after"):  # in order: the last one stays
        scored[c["attempt_id"]].update(scores=c["after"]["scores"], corrected=True)
    places = await exams.places(rows)
    versions = {v["id"]: v for v in await db.select_in(
        "case_versions", "id", {r["version_id"] for r in rows if r["version_id"]}, "id,case_id,version")}
    logins = {s["id"]: s["login"] for s in await db.select_in("students", "id", {r["student_id"] for r in rows if r["student_id"]}, "id,login")}
    for r in rows:
        version = versions.get(r["version_id"]) or {"case_id": None, "version": None}
        r.update(case_id=version["case_id"], version=version["version"], login=logins.get(r["student_id"], ""),
                 exam=places.get(r["id"]), groups=(group_of or {}).get(r["student_id"], []))
    return rows


def latest(rows: list) -> list:
    """One attempt for each student and case: the last finished one, or the unfinished one if there is no other."""
    chosen = {}
    for r in rows:  # newest first
        key = (r["student_id"], r["case_id"] or r["title"])
        if r["state"] != "voided" and (key not in chosen or chosen[key]["state"] == "in_progress" and r["state"] != "in_progress"):
            chosen[key] = r
    return [r for r in rows if chosen.get((r["student_id"], r["case_id"] or r["title"])) is r]


# ── Counting ─────────────────────────────────────────
def average(values: list):
    return rounded(sum(map(exact, values), Fraction(0)) / len(values)) if values else None


def middle(values: list):
    return rounded(Fraction(median(map(exact, values)))) if values else None


def finished(rows: list) -> list:
    return [r for r in rows if r["state"] in FINISHED]


def score_figures(rows: list) -> dict:
    """Of attempts at one case version. Pass and fail are those in force, by the pass mark each attempt began with."""
    scores = [r["score"] for r in rows if r["score"] is not None and r["state"] != "voided"]
    return {"graded": len(scores), "average": average(scores), "median": middle(scores),
            "lowest": min(scores, default=None), "highest": max(scores, default=None),
            "passed": sum(bool(r["passed"]) for r in rows if r["score"] is not None and r["state"] != "voided")}


def volume(rows: list) -> dict:
    valid = [r for r in rows if r["state"] != "voided"]
    return {"students": len({r["student_id"] for r in valid}), "attempts": len(valid), "finished": len(finished(valid))}


def by_case(rows: list) -> list:
    found = {}
    for r in rows:
        found.setdefault(r["version_id"] or r["title"], []).append(r)
    result = [{**{k: made[0][k] for k in ("version_id", "case_id", "version", "title")}, **volume(made), **score_figures(made),
               "with_critical": sum(has_critical(r) for r in made if r["state"] != "voided")} for made in found.values()]
    return sorted(result, key=lambda c: (c["title"], c["version"] or 0))


def has_critical(row: dict) -> bool:
    return any(c["critical"] for c in row["criteria"])


def by_stage(rows: list, one_version: bool) -> list:
    """Time is without pauses. The scores are those in force."""
    done, result = [r for r in finished(rows) if r["stages"]], []
    for stage in STAGES:
        logs = [r["stages"][stage] for r in done if stage in r["stages"]]
        scores = [r["scores"][stage] for r in finished(rows) if r["score"] is not None and r["scores"].get(stage) is not None]
        weights = {r["weights"][stage] for r in rows if r["weights"]}
        result.append({
            "id": stage, "name": STAGE_NAMES[stage], "finished": len(logs), "timed_out": sum(s["ended"] == "timeout" for s in logs),
            "omitted": sum(bool(s["missing"]) for s in logs), "seconds": average([s["seconds"] for s in logs]),
            "allocated": average([s["allocated"] for s in logs if s["allocated"] is not None]),
            **({"weight": weights.pop() if len(weights) == 1 else None, "graded": len(scores), "average": average(scores), "median": middle(scores)}
               if one_version else {})})
    return result


def omissions(rows: list, one_version: bool) -> list:
    """Required answers left empty, of the finished attempts that had this task.

    The questions a case adds and the images differ from case to case, so with several versions they are one line each.
    The common questions then have their common wording.
    """
    found = {}
    common = {(stage, t["id"]): t["label"] for stage, tasks in cases.common_tasks({}).items() for t in tasks}
    for r in finished(rows):
        tasks = {}
        for t in r["tasks"]:
            if t["optional"]:
                continue
            if one_version:
                key, label = t["id"], t["label"]
            elif t["image"]:
                key, label = "image", "Descriptions of the opened images"
            elif is_added(t):
                key, label = "added", "Questions added by the authors of the cases"
            else:
                key, label = t["id"], common.get((t["stage"], t["id"]), "Question of the stage" if t["id"] == "task_answer" else t["label"])
            entry = tasks.setdefault((t["stage"], key), [label, t["image"], False])
            entry[2] = entry[2] or t["missing"]
        for key, (label, image, missing) in tasks.items():
            entry = found.setdefault(key, {"stage": key[0], "id": key[1], "label": label, "image": image, "of": 0, "missing": 0})
            entry["of"] += 1
            entry["missing"] += missing
    return sorted(found.values(), key=lambda t: STAGES.index(t["stage"]))


def is_added(task: dict) -> bool:
    return bool(TASK_ID.match(task["id"]))


def is_omitted(row: dict, stage: str, task: str) -> bool:
    return any(t["missing"] and t["stage"] == stage and (t["id"] == task or task == "image" and t["image"] or task == "added" and is_added(t))
               for t in row["tasks"])


def by_criterion(rows: list) -> list:
    """How the AI judged each criterion of one version, by its permanent ID. Corrections change scores of stages, not this."""
    found = {}
    for r in rows:
        for c in r["criteria"] if r["score"] is not None and r["state"] != "voided" else []:
            entry = found.setdefault(c["id"], {**{k: c[k] for k in ("id", "stage", "expected")}, "met": 0, "partial": 0, "not_met": 0,
                                               "not_applicable": 0, "critical": 0})
            entry[c["result"]] += 1
            entry["critical"] += c["critical"]
    for c in found.values():
        c["of"] = c["met"] + c["partial"] + c["not_met"]
    return sorted(found.values(), key=lambda c: (-(c["not_met"] / c["of"] if c["of"] else 0), STAGES.index(c["stage"]), c["id"]))


def trend(rows: list, zone: ZoneInfo) -> dict:
    """Average score by the day the attempt began, or by weeks from Monday when they span more than a month."""
    days = {}
    for r in rows:
        if r["score"] is not None and r["state"] != "voided":
            days.setdefault(work.parse(r["started_at"]).astimezone(zone).date(), []).append(r["score"])
    unit = "day"
    if days and (max(days) - min(days)).days > 31:
        unit, weeks = "week", {}
        for day, scores in days.items():
            weeks.setdefault(day - timedelta(days=day.weekday()), []).extend(scores)
        days = weeks
    return {"unit": unit, "points": [{"start": day.isoformat(), "graded": len(scores), "average": average(scores)}
                                     for day, scores in sorted(days.items())]}


def summary(rows: list, enrolled: list, groups: dict, zone: ZoneInfo) -> dict:
    """`rows`: facts of one mode. `enrolled`: IDs of the students asked about. `groups`: {ID: {name, student_ids}}."""
    valid = [r for r in rows if r["state"] != "voided"]
    scored = [r for r in valid if r["score"] is not None]
    states = Counter(r["state"] for r in rows)
    done, versions = finished(valid), {r["version_id"] for r in scored}
    timed = [r for r in done if r["stages"]]
    one = len(versions) == 1

    def students(made: list) -> int:
        return len({r["student_id"] for r in made} & set(enrolled))

    def part(made: list) -> dict:
        return {**volume(made), **(score_figures(made) if one else {})}
    first = scored[0] if one else None
    in_groups = {s for g in groups.values() for s in g["student_ids"]}
    listed = [(g_id, g["name"], set(g["student_ids"]) & set(enrolled)) for g_id, g in groups.items()]
    if groups and (alone := set(enrolled) - in_groups):
        listed.append((None, "Not in a group", alone))
    return {
        "students": {"enrolled": len(enrolled), "started": students(valid), "finished": students(done), "graded": students(scored),
                     "passed": students([r for r in scored if r["passed"]]) if one else None},
        "attempts": {
            "started": len(valid), "finished": len(done), "graded": len(scored),
            "without_rubric": sum(r["score"] is None and r["state"] in ("review", "published", "completed") for r in valid),
            **{k: states[k] for k in ("in_progress", "submitted", "failed", "review", "published", "voided")},
            "timed": len(timed), "timed_out": sum(r["stages"].get(STAGES[-1], {}).get("ended") == "timeout" for r in timed),
            "omitted": sum(any(s["missing"] for s in r["stages"].values()) for r in timed),
            "corrected": sum(r["corrected"] for r in scored), "with_critical": sum(map(has_critical, scored))},
        "versions_scored": len(versions),
        # The same work can score differently at another level, or by another version of the rules of the levels.
        "level_rules": [{"level": LEVELS.get(level, "No level"), "version": version, "graded": n} for (level, version), n in sorted(
            Counter((r["difficulty"], r["difficulty_version"]) for r in scored).items(), key=lambda x: (str(x[0][0]), x[0][1] or 0))],
        # The scores below are there only if all of them come from this version.
        "version": first and {k: first[k] for k in ("version_id", "title", "version", "passing_threshold")},
        "scores": score_figures(scored) if one else None,
        "cases": by_case(rows), "stages": by_stage(valid, one),
        "groups": [{"id": g, "name": name, "enrolled": len(members), **part([r for r in valid if r["student_id"] in members])}
                   for g, name, members in listed],
        "levels": [{"id": level, "name": LEVELS.get(level, "No level (earlier attempts)"),
                    **part([r for r in valid if r["difficulty"] == level])}
                   for level in (*LEVELS, None) if any(r["difficulty"] == level for r in valid)],
        "trend": trend(scored, zone) if one else None,
        "omissions": omissions(valid, len({r["version_id"] for r in valid}) == 1),
        "criteria": by_criterion(scored) if one else None}
