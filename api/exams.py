"""Rules of exams and of access to practice, for the student API and the staff API.

An exam (`exam_sessions`) has cases with a pinned version and level, participants and a window of time. A run is one go of
a student through all its cases; its order is drawn when it begins. Nothing here is stored as a state: `plan` works it out
from the window, the runs and the attempts, so it cannot be out of date.

A case can be started while the window is open. A started one always gets its full 25 minutes.
"""
import json
import secrets
from datetime import datetime

from . import attempts as work, auth, cases, db

ATTEMPT_COLUMNS = ("id,student_id,exam_run_id,exam_case_id,status,started_at,finished_at,voided_at,score,passed,published_at,"
                   "allocation,stage,active_seconds,clock_started_at")


# ── State of one participant ─────────────────────────
def window(session: dict, participant: dict) -> tuple:
    closes = work.parse(session["closes_at"])
    if participant["extended_until"]:
        closes = max(closes, work.parse(participant["extended_until"]))
    return work.parse(session["opens_at"]), closes


def is_running(attempt: dict) -> bool:
    """False also when the time is up and the server has not submitted the work yet."""
    return attempt["status"] == "in_progress" and work.clock(attempt)["total_left"] > 0


def attempt_state(attempt: dict, job_state) -> str:
    if attempt["status"] == "in_progress":
        return "in_progress" if is_running(attempt) else "submitted"
    if attempt["status"] == "submitted":
        return {"running": "processing", "failed": "failed"}.get(job_state, "submitted")
    return "published" if attempt["published_at"] else "review"


def plan(session: dict, participant: dict, runs: list, attempts: list, at: datetime, jobs: dict = None) -> dict:
    """Where a participant is and what comes next.

    States of a case: assigned, not_started, in_progress, submitted, processing, failed (its evaluation), review, published,
    expired, voided. A participant can also be `incomplete`: began, but the window closed before every case was started.
    """
    opens, closes = window(session, participant)
    is_open = session["status"] == "assigned" and opens <= at < closes
    unopened = "assigned" if session["status"] == "assigned" and at < opens else "not_started" if is_open else "expired"
    result, upcoming, current, states = [], None, None, []
    for run in sorted(runs, key=lambda r: r["number"]):
        listed = []
        for number, exam_case_id in enumerate(run["case_order"], 1):
            made = [a for a in attempts if (a["exam_run_id"], a["exam_case_id"]) == (run["id"], exam_case_id)]
            valid = next((a for a in made if not a["voided_at"]), None)
            if valid:
                state = attempt_state(valid, (jobs or {}).get(valid["id"]))
                if state == "in_progress":
                    current = valid
            else:
                state = "voided" if made and not is_open else unopened
                upcoming = upcoming or {"run": run["number"], "run_id": run["id"], "number": number, "exam_case_id": exam_case_id}
            states.append(state)
            listed.append({"exam_case_id": exam_case_id, "number": number, "state": state, "attempt": valid,
                           "voided": [a for a in made if a["voided_at"]]})
        result.append({"id": run["id"], "number": run["number"], "started_at": run["started_at"], "cases": listed})
    runs_left = max(0, session["attempt_limit"] + participant["extra_runs"] - len(runs))
    if upcoming:
        state = "in_progress" if is_open or current else "incomplete"
    elif not runs:
        state = unopened
    else:  # the least advanced case decides
        state = next(s for s in ("in_progress", "submitted", "processing", "failed", "review", "published") if s in states)
    if not upcoming and runs_left:
        upcoming = {"run": len(runs) + 1, "run_id": None, "number": 1, "exam_case_id": None}
    return {"state": state, "is_open": is_open, "opens_at": opens.isoformat(), "closes_at": closes.isoformat(), "runs": result,
            "runs_left": runs_left, "current": current, "next": upcoming if is_open and not current else None}


def new_order(session: dict, exam_cases: list) -> list:
    order = [c["id"] for c in sorted(exam_cases, key=lambda c: c["position"])]
    if session["case_order"] == "random":
        secrets.SystemRandom().shuffle(order)
    return order


# ── The student's exams ──────────────────────────────
async def of_student(student_id: str, exam_id: str = None) -> list:
    """[(session, its cases, plan)] of the exams this student takes part in. Drafts do not exist for a student."""
    mine = {p["session_id"]: p for p in await db.select("exam_participants", student_id=db.eq(student_id),
                                                        **({"session_id": db.eq(exam_id)} if exam_id else {}))}
    if not mine:
        return []
    sessions = await db.select_in("exam_sessions", "id", mine, status="in.(assigned,cancelled)")
    if not sessions:
        return []
    ids = [s["id"] for s in sessions]
    exam_cases = await db.select_in("exam_cases", "session_id", ids)
    runs = await db.select_in("exam_runs", "session_id", ids, student_id=db.eq(student_id))
    made = await db.select_in("attempts", "exam_run_id", [r["id"] for r in runs], columns=ATTEMPT_COLUMNS)
    at = auth.now()
    return [(s, [c for c in exam_cases if c["session_id"] == s["id"]],
             plan(s, mine[s["id"]], [r for r in runs if r["session_id"] == s["id"]], made, at))
            for s in sorted(sessions, key=lambda s: s["opens_at"], reverse=True)]


STUDENT_STATES = {"processing": "submitted", "failed": "submitted", "review": "submitted"}


def for_student(session: dict, exam_cases: list, planned: dict) -> dict:
    """Says how many cases there are, but not which, and nothing of the evaluation before it is published."""
    upcoming, current = planned["next"], planned["current"]
    return {"id": session["id"], "title": session["title"], "instructions": session["instructions"],
            "timezone": session["timezone"], "cancelled": session["status"] == "cancelled",
            "state": STUDENT_STATES.get(planned["state"], planned["state"]), "cases": len(exam_cases),
            "minutes_per_case": cases.TOTAL_MINUTES, "runs_left": planned["runs_left"],
            **{k: planned[k] for k in ("is_open", "opens_at", "closes_at")},
            "next": upcoming and {k: upcoming[k] for k in ("run", "number")}, "current": current and current["id"]}


async def places(attempts: list) -> dict:
    """{attempt ID: {exam_id, title, run, number, of}} for attempts at exams."""
    found = [a for a in attempts if a.get("exam_run_id")]
    if not found:
        return {}
    runs = {r["id"]: r for r in await db.select_in("exam_runs", "id", {a["exam_run_id"] for a in found})}
    titles = {s["id"]: s["title"] for s in await db.select_in("exam_sessions", "id", {r["session_id"] for r in runs.values()},
                                                              columns="id,title")}
    return {a["id"]: {"exam_id": r["session_id"], "title": titles[r["session_id"]], "run": r["number"],
                      "number": r["case_order"].index(a["exam_case_id"]) + 1, "of": len(r["case_order"])}
            for a in found for r in [runs[a["exam_run_id"]]]}


# ── Practice ─────────────────────────────────────────
async def with_copies(case_ids) -> dict:
    """{case ID: those of `case_ids` that show the same patient}: each case itself, its copies and what it was copied from."""
    families = {}
    for c in await db.select_in("cases", "id", set(case_ids), "id,family_id"):
        families.setdefault(c["family_id"], []).append(c["id"])
    return {c["id"]: families[c["family_id"]] for c in await db.select_in("cases", "family_id", families, "id,family_id")}


async def locked_cases(student_id: str, besides: str = None) -> set:
    """Cases of the exams that are open for this student now, and their copies: practising them shows the expected answers."""
    locked = set()
    for session, exam_cases, planned in await of_student(student_id):
        if session["id"] != besides and session["locks_practice"] and (planned["is_open"] or planned["current"]):
            locked |= {c["case_id"] for c in exam_cases}
    return set(await with_copies(locked))


async def refuse_during_exam(attempt: dict):
    """An exam of the same case closes also the practice begun before and the results of practice and of earlier exams.

    What the open exam itself has published stays readable: the instructor confirmed that. But not once it is annulled,
    because the student may then take the case again. Work at an exam in progress is never stopped.
    """
    own = None
    if attempt.get("exam_run_id"):
        if attempt["status"] == "in_progress":
            return
        if not attempt["voided_at"]:
            own = (await db.select_one("exam_runs", "session_id", id=db.eq(attempt["exam_run_id"])))["session_id"]
    if not attempt.get("case_version_id"):
        return
    if locked := await locked_cases(attempt["student_id"], besides=own):
        version = await db.select_one("case_versions", "case_id", id=db.eq(attempt["case_version_id"]))
        if version["case_id"] in locked:
            raise work.Refused("exam_open", "This case is closed while you have an exam open.")


async def practice_cases(student: dict) -> list:
    """The cases this student may practise now, each with the `levels` allowed."""
    organization_id = student["organization_id"]
    listed = await cases.list_for(organization_id)
    rules = {r["case_id"]: r for r in await db.select("practice_access", organization_id=db.eq(organization_id))} \
        if organization_id else {}
    groups = {m["group_id"] for m in await db.select("group_members", "group_id", student_id=db.eq(student["id"]))} \
        if any(r["access"] == "selected" for r in rules.values()) else set()

    def allowed(rule) -> bool:
        return not rule or rule["access"] == "everyone" or rule["access"] == "selected" and bool(
            student["id"] in rule["student_ids"] or groups & set(rule["group_ids"]))
    locked = await locked_cases(student["id"])
    return [{**c, "levels": rules[c["id"]]["levels"] if c["id"] in rules else [l["id"] for l in cases.levels()]}
            for c in listed if c["id"] not in locked and allowed(rules.get(c["id"]))]


# ── Who has seen the cases ───────────────────────────
async def seen_before(session_id, student_ids: list, case_ids: list) -> list:
    """Earlier attempts of these students at these cases or their copies, at any level and version, apart from this exam's own."""
    if not student_ids or not case_ids:
        return []
    same = await with_copies(case_ids)
    versions = {v["id"]: same[v["case_id"]] for v in await db.select_in("case_versions", "case_id", same, columns="id,case_id")}
    rows = await db.select_in("attempts", "student_id", student_ids, case_version_id=db.is_in(versions), columns=
                              "id,student_id,case_version_id,mode,difficulty,status,started_at,published_at,exam_run_id")
    own = {r["id"] for r in await db.select_all("exam_runs", "id", session_id=db.eq(session_id))} if session_id else set()
    found = {}
    for a in sorted(rows, key=lambda a: a["started_at"]):
        for case_id in versions[a["case_version_id"]] if a["exam_run_id"] not in own else ():
            entry = found.setdefault((a["student_id"], case_id), {"attempts": 0, "saw_answers": False})
            # A finished practice shows the expected answers, an exam only after its publication.
            saw = a["status"] == "completed" and (a["mode"] == "practice" or bool(a["published_at"]))
            entry.update(attempts=entry["attempts"] + 1, saw_answers=entry["saw_answers"] or saw,
                         last={k: a[k] for k in ("mode", "difficulty", "started_at")})
    return [{"student_id": s, "case_id": c, **entry} for (s, c), entry in found.items()]


def fingerprint(seen: list) -> str:
    """Names what the instructor was warned about: a new attempt meanwhile needs a new look."""
    return auth.digest(json.dumps(sorted((s["student_id"], s["case_id"], s["attempts"]) for s in seen)))[:16]
