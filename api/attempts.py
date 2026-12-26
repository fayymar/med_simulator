"""The clock, the stages and the saved work of an attempt.

The server alone decides how much time is left. Nothing runs in the background to
move an attempt on: its row says how much time was used and since when the clock
runs, and every request first brings the attempt up to date (`settle`).

Stage k ends when the time used reaches the sum of the first k allocations. So time
saved in one stage moves to the next by itself, and the total is always 25 minutes.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from weakref import WeakValueDictionary

from fastapi import HTTPException

from . import auth, cases, config, db
from .cases import STAGES, TOTAL_MINUTES
from .web import as_text

log = logging.getLogger("uvicorn.error")

TOTAL_SECONDS = TOTAL_MINUTES * 60
ANSWER_MAX_CHARS = 20000
# Answers sent when the time ran out may arrive this much later. The clock does not
# wait: the next stage began at the moment the time ran out.
GRACE_SECONDS = 5

# What a change to an unfinished attempt may touch.
MUTABLE = ("status", "stage", "active_seconds", "clock_started_at", "stage_log", "answers", "page_id", "finished_at")


class Refused(Exception):
    """The attempt is not in a state for this request. `code` tells the page what to do."""

    def __init__(self, code: str, detail: str, status: int = 409, **extra):
        super().__init__(detail)
        self.status, self.body = status, {"detail": detail, "code": code, **extra}


# One change at a time per attempt. Between two server processes `revision` does the same.
_locks = WeakValueDictionary()


def lock(name: str) -> asyncio.Lock:
    return _locks.setdefault(name, asyncio.Lock())


# ── Clock ────────────────────────────────────────────
def parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def has_clock(attempt: dict) -> bool:
    """False for attempts started before phase 2."""
    return attempt.get("allocation") is not None


def used(attempt: dict, at: datetime) -> float:
    running = (at - parse(attempt["clock_started_at"])).total_seconds() if attempt["clock_started_at"] else 0
    return attempt["active_seconds"] + max(0, running)


def boundary(attempt: dict) -> int:
    """The time used at which the current stage ends."""
    return sum(attempt["allocation"][s] for s in STAGES[:STAGES.index(attempt["stage"]) + 1])


def clock(attempt: dict) -> dict:
    if attempt["status"] != "in_progress":
        return {"status": attempt["status"]}
    now_used = used(attempt, auth.now())
    return {"status": "in_progress", "stage": attempt["stage"], "paused": not attempt["clock_started_at"],
            "stage_left": max(0, boundary(attempt) - now_used), "total_left": max(0, TOTAL_SECONDS - now_used)}


# ── Stages ───────────────────────────────────────────
def is_answered(text) -> bool:
    """Spaces, line breaks and punctuation alone are not an answer."""
    return any(c.isalnum() for c in text or "")


async def load_orders(attempt: dict):
    """What was ordered decides which images need a description. Call it before anything that reads the tasks.

    Nothing can be ordered in the other stages, so they do not cost a query.
    """
    attempt["orders"] = await db.select(
        "attempt_orders", "stage,item_key", attempt_id=db.eq(attempt["id"]), order="id"
    ) if attempt["stage"] in cases.LABELS else []


def missing(attempt: dict, case: dict) -> list:
    """The required answers of the current stage that are not there."""
    given = attempt["answers"].get(attempt["stage"], {})
    return [t["id"] for t in cases.tasks(case, attempt, attempt["orders"])[attempt["stage"]]
            if not t.get("optional") and not is_answered(given.get(t["id"]))]


def close_stage(attempt: dict, case: dict, end: float, ended: str):
    """Ends the current stage at `end` seconds of used time and opens the next one or submits the work."""
    stage = attempt["stage"]
    before = sum(s["seconds"] for s in attempt["stage_log"].values())
    attempt["stage_log"][stage] = {"seconds": round(end - before, 3), "ended": ended, "missing": missing(attempt, case)}
    if stage != STAGES[-1]:
        attempt["stage"] = STAGES[STAGES.index(stage) + 1]
        return
    finished = auth.now()
    if attempt["clock_started_at"]:
        finished = parse(attempt["clock_started_at"]) + timedelta(seconds=end - attempt["active_seconds"])
    attempt.update(stage=None, status="submitted", finished_at=finished.isoformat(), active_seconds=end,
                   clock_started_at=None)


def settle(attempt: dict, case: dict, at: datetime, grace: float = GRACE_SECONDS) -> bool:
    """Closes every stage whose time has run out, however long ago. True if something changed.

    Any request may come first after the time ran out, so all of them leave the grace to the last answers.
    """
    changed = False
    while attempt["stage"] and used(attempt, at) >= boundary(attempt) + grace:
        close_stage(attempt, case, boundary(attempt), "timeout")
        changed = True
    return changed


def put_answers(attempt: dict, case: dict, sent):
    """Saves answers of the current stage. `sent` is {task ID: text}."""
    known = {t["id"] for t in cases.tasks(case, attempt, attempt["orders"])[attempt["stage"]]}
    if not isinstance(sent, dict) or not set(sent) <= known:
        raise HTTPException(400, "Invalid answers")
    texts = {task: as_text(text, "answer", ANSWER_MAX_CHARS) for task, text in sent.items()}
    attempt["answers"][attempt["stage"]] = {**attempt["answers"].get(attempt["stage"], {}), **texts}


# ── Saving ───────────────────────────────────────────
async def dialogue_and_orders(attempt_id: str) -> tuple:
    return await asyncio.gather(
        db.select("attempt_messages", "role,content,client_id", attempt_id=db.eq(attempt_id), order="seq"),
        db.select("attempt_orders", "stage,item_key,label,available,requested_as", attempt_id=db.eq(attempt_id), order="id"))


def order_line(order: dict) -> str:
    """An order in the submitted work. A request in own words keeps its wording."""
    if order["item_key"].startswith(cases.OWN_WORDS):
        return f"{order['label']} (own request, not available)"
    return order["label"]


def record(case: dict, turns: list, orders: list) -> dict:
    """What the student did, stage by stage, apart from the written answers."""
    blocks = {stage: {} for stage in STAGES}
    blocks["anamnesis"]["transcript"] = [{"role": "patient", "text": case["greeting"]}] + [
        {"role": t["role"], "text": t["content"]} for t in turns]
    for stage in cases.LABELS:
        blocks[stage]["ordered"] = [order_line(o) for o in orders if o["stage"] == stage]
    return blocks


async def submission(attempt: dict, case: dict) -> dict:
    """The finished work as instructors and the reviewer see it."""
    turns, orders = await dialogue_and_orders(attempt["id"])
    blocks = record(case, turns, orders)
    for stage, tasks in cases.tasks(case, attempt, orders).items():
        done, given = attempt["stage_log"][stage], attempt["answers"].get(stage, {})
        blocks[stage].update(
            {t["id"]: given.get(t["id"], "") for t in tasks}, 
            tasks=[{k: t[k] for k in ("id", "label", "image", "optional") if k in t} for t in tasks],
            duration_seconds=round(done["seconds"]), ended=done["ended"], missing=done["missing"])
    return {"blocks": blocks, "diagnosis": blocks["final"]["diagnosis"],
            "treatment_plan": blocks["final"].get("treatment_plan", ""), "duration_seconds": round(attempt["active_seconds"])}


async def save(attempt: dict, case: dict, **more):
    """Writes the whole state at once, with `more` columns if given. Nothing is written if somebody else has changed it meanwhile."""
    values = {**{name: attempt.get(name) for name in MUTABLE}, **more}
    values["revision"] = attempt["revision"] + 1
    values["expires_at"] = (parse(attempt["clock_started_at"]) + timedelta(
        seconds=TOTAL_SECONDS - attempt["active_seconds"])).isoformat() if attempt["clock_started_at"] else None
    if attempt["status"] == "submitted":
        values.update(await submission(attempt, case))
    if not await db.update("attempts", values, id=db.eq(attempt["id"]), revision=db.eq(attempt["revision"]),
                           status="eq.in_progress"):
        raise Refused("changed", "This was changed at the same time elsewhere. Please try again.")
    attempt.update(values)


# ── What the page needs to go on from any point ──────
async def state(attempt: dict, case: dict) -> dict:
    if attempt["status"] != "in_progress":
        return {"attempt_id": attempt["id"], "clock": clock(attempt), "answers": attempt["answers"]}
    turns, orders = await dialogue_and_orders(attempt["id"])
    return {
        "attempt_id": attempt["id"], "mode": attempt["mode"], "clock": clock(attempt),
        "allocation": attempt["allocation"], "stage_log": attempt["stage_log"], "answers": attempt["answers"],
        **cases.opening(case, attempt, orders, STAGES[:STAGES.index(attempt["stage"]) + 1]),
        "turns": [{"id": t["client_id"], "role": t["role"], "text": t["content"]} for t in turns],
        "results": {stage: [cases.result(case, attempt["id"], stage, o["item_key"], o["label"]) for o in orders
                            if o["stage"] == stage] for stage in cases.LABELS},
    }


# ── Attempts nobody came back to ─────────────────────
async def submit_expired():
    """Submits the work of students who left and did not return before the time ran out."""
    limit = (auth.now() - timedelta(seconds=GRACE_SECONDS)).isoformat()
    for row in await db.select("attempts", "id", status="eq.in_progress", expires_at=f"lt.{limit}", limit="100"):
        async with lock(row["id"]):
            attempt = await db.select_one("attempts", id=db.eq(row["id"]), status="eq.in_progress")
            if attempt:
                case = await cases.load(attempt["case_version_id"])
                await load_orders(attempt)
                if settle(attempt, case, auth.now()):
                    await save(attempt, case)


async def watch():
    while True:
        try:
            await submit_expired()
        except (db.DatabaseError, Refused) as e:
            log.warning("Expired attempts: %s", e)  # tried again next time
        except Exception:
            log.exception("Expired attempts")
        await asyncio.sleep(config.EXPIRY_CHECK_SECONDS)
