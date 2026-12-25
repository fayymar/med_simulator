"""The queue of AI evaluations, and the grade in force.

The database makes a job in `grading_jobs` together with the submitted work. This module takes the jobs that are due,
several at a time, whether or not the student is waiting. A failure is tried again later; after the last try the job
stays `failed` until somebody asks for it again. The work itself is saved before and does not depend on this.

    pending ──▶ running ──▶ done
       ▲           ├─ failed, tries left ─▶ pending, later      cancelled: the attempt was annulled
       └─ retry ── failed                                       running past `due_at`: the server died, taken again
"""
import asyncio
import logging
import time
from datetime import timedelta
from weakref import WeakValueDictionary

from . import ai, auth, cases, config, db, evaluation, scoring
from .authoring import STAGE_NAMES
from .cases import STAGES

log = logging.getLogger("uvicorn.error")

MAX_TRIES = len(config.GRADING_RETRY_SECONDS) + 1
TIME_LIMIT = 280   # seconds for one try
LEASE = 330        # after this a running job counts as abandoned; longer than TIME_LIMIT
OTHER_AI_TRIES = 2  # the last tries go to the other provider, if it has a key

_wake = asyncio.Event()
_running = {}      # attempt ID → task
_finished = WeakValueDictionary()  # attempt ID → event for the students waiting in this process


# ── One evaluation ───────────────────────────────────
async def evaluate(attempt: dict, provider: str) -> dict:
    """The evaluation of a submitted attempt: by the rubric of its case version, or in words if it has none."""
    case, rubric = await asyncio.gather(cases.load(attempt["case_version_id"]), cases.load_rubric(attempt["case_version_id"]))
    made_by = {"model": ai.evaluator_model(provider), "at": auth.now().isoformat()}
    if not rubric:
        points = await ai.review([
            {"role": "system", "content": evaluation.EVALUATOR_SYSTEM},
            {"role": "user", "content": evaluation.evaluator_prompt(
                cases.evaluator_context(case), attempt["blocks"], cases.level(attempt))}], provider)
        return {"kind": "review", **points, **made_by}

    orders = await db.select("attempt_orders", "stage,item_key,label", attempt_id=db.eq(attempt["id"]), order="id")
    work = scoring.Work(attempt["blocks"], orders, case["assets"])
    known, asked = scoring.to_judge(rubric, case, work)
    outcomes, recommendations, problems = {k: o for k, o in known.items() if k not in asked}, [], {}
    for _ in range(2):  # the second time only what was wrong the first time
        left = [{**c, **({"your_last_answer_was_refused": problems[key]} if key in problems else {})}
                for key, c in asked.items() if key not in outcomes]
        if not left:
            break
        answer = await ai.structured(
            evaluation.grader_messages(cases.evaluator_context(case), case, orders, work.written(), left),
            evaluation.GRADER_SCHEMA, timeout=120, provider=provider)
        judged, problems = scoring.read_answer(answer, {c["id"]: asked[c["id"]] for c in left}, known, work)
        outcomes.update(judged)
        if not recommendations and isinstance(answer.get("recommendations"), list):
            recommendations = [r.strip()[:500] for r in answer["recommendations"] if isinstance(r, str) and r.strip()][:4]
    if problems:
        raise ai.ReviewFailed(f"Unusable answer for {len(problems)} criteria: {next(iter(problems.values()))}")
    level = cases.level(attempt)
    outcomes = {c["id"]: scoring.apply_level(outcomes[c["id"]], c, level) for c in rubric["criteria"]}
    return {**scoring.grade(rubric, outcomes, work), "without_reasons": (level or {}).get("without_reasons"),
            "recommendations": recommendations,
            "grader_version": evaluation.GRADER_VERSION, **made_by, **({} if asked else {"model": None})}


async def finish(attempt_id: str, provider: str) -> str:
    """Evaluates the attempt and saves the result. Returns the final state of the job."""
    attempt = await db.select_one("attempts", id=db.eq(attempt_id))
    if attempt["status"] == "completed":
        return "done"
    if attempt["voided_at"] or attempt["status"] != "submitted" or not attempt["case_version_id"]:
        return "cancelled"
    if not ai.evaluator_ready(provider):
        raise ai.ReviewFailed("The AI service is not configured")
    result = await evaluate(attempt, provider)
    # Only once: if another server has saved an evaluation meanwhile, that one stays.
    await db.update("attempts", {"evaluation": result, "status": "completed", "score": result.get("total"),
                                 "passed": result.get("passed")}, id=db.eq(attempt_id), status="eq.submitted")
    return "done"


# ── The queue ────────────────────────────────────────
async def set_job(attempt_id: str, **values):
    await db.update("grading_jobs", {**values, "updated_at": auth.now().isoformat()}, attempt_id=db.eq(attempt_id))


def later(seconds: float) -> str:
    return (auth.now() + timedelta(seconds=seconds)).isoformat()


async def claim(job: dict) -> bool:
    """Takes a job, unless another server was faster. A job that has killed the server every time is given up."""
    given_up = job["tries"] >= MAX_TRIES
    values = {"state": "failed", "last_error": "The server stopped during every try"} if given_up else {
        "state": "running", "tries": job["tries"] + 1, "due_at": later(LEASE)}
    taken = await db.update("grading_jobs", {**values, "updated_at": auth.now().isoformat()},
                            attempt_id=db.eq(job["attempt_id"]), state=db.eq(job["state"]), tries=db.eq(job["tries"]))
    return bool(taken) and not given_up


async def run(job: dict):
    attempt_id, tries, error = job["attempt_id"], job["tries"] + 1, None
    try:
        try:
            async with asyncio.timeout(TIME_LIMIT):
                state = await finish(attempt_id, ai.other_evaluator() if tries > MAX_TRIES - OTHER_AI_TRIES else config.EVALUATOR_AI)
        except asyncio.CancelledError:  # the server is stopping: the next one starts at once
            await asyncio.shield(set_job(attempt_id, state="pending", tries=tries - 1, due_at=later(0)))
            raise
        except ai.ReviewFailed as e:
            error = str(e) or "The AI gave no usable answer"
        except TimeoutError:
            error = "The AI took too long"
        except scoring.NotGradable as e:
            error, tries = str(e), MAX_TRIES  # trying again would not help
        except db.DatabaseError as e:
            error = f"Database: {e}"
        except Exception as e:
            log.exception("Grading of %s", attempt_id)
            error = type(e).__name__
        if not error:
            await set_job(attempt_id, state=state, last_error=None)
            return
        log.warning("Grading of %s, try %s: %s", attempt_id, tries, error)
        if tries >= MAX_TRIES:
            await set_job(attempt_id, state="failed", last_error=error)
        else:
            await set_job(attempt_id, state="pending", last_error=error, due_at=later(config.GRADING_RETRY_SECONDS[tries - 1]))
    except db.DatabaseError as e:
        log.warning("Grading of %s: %s", attempt_id, e)  # the job stays `running` and is taken again after LEASE
    finally:
        _running.pop(attempt_id, None)
        _wake.set()
        if waiting := _finished.pop(attempt_id, None):
            waiting.set()


async def take_due():
    free = config.GRADERS - len(_running)
    if free <= 0:
        return
    for job in await db.select("grading_jobs", state="in.(pending,running)", due_at=f"lt.{later(0)}", order="due_at",
                               limit=str(free)):
        if job["attempt_id"] not in _running and await claim(job):
            _running[job["attempt_id"]] = asyncio.create_task(run(job))


async def watch():
    while True:
        _wake.clear()
        try:
            await take_due()
        except db.DatabaseError as e:
            log.warning("Grading queue: %s", e)  # tried again next time
        except Exception:
            log.exception("Grading queue")
        try:
            await asyncio.wait_for(_wake.wait(), config.GRADING_CHECK_SECONDS)
        except TimeoutError:
            pass


async def stop():
    """Gives the unfinished jobs back when the server stops."""
    tasks = list(_running.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def wait(attempt_id: str) -> str:
    """Waits a little for the evaluation. Returns the state of the job."""
    _wake.set()
    end = time.monotonic() + config.GRADING_WAIT_SECONDS
    while True:
        done = _finished.setdefault(attempt_id, asyncio.Event())
        job = await db.select_one("grading_jobs", "state", attempt_id=db.eq(attempt_id))
        state, left = job["state"] if job else "failed", end - time.monotonic()
        if state not in ("pending", "running") or left <= 0:
            return state
        try:
            await asyncio.wait_for(done.wait(), min(5, left))  # another server may be doing it, so look again
        except TimeoutError:
            pass


async def retry(attempt_id: str) -> bool:
    """Puts a failed job into the queue again. An evaluation that exists is never made anew."""
    again = await db.update("grading_jobs", {"state": "pending", "tries": 0, "due_at": later(0), "updated_at": later(0)},
                            attempt_id=db.eq(attempt_id), state="eq.failed")
    _wake.set()
    return bool(again)


# ── The grade in force ───────────────────────────────
async def revisions(attempt_id: str) -> list:
    return await db.select("grade_revisions", attempt_id=db.eq(attempt_id), order="number")


def in_force(attempt: dict, corrections: list) -> dict:
    """The grade that counts now, for the student and the staff. None for a review without scores."""
    evaluation = attempt.get("evaluation") or {}
    if evaluation.get("kind") != "rubric":
        return None
    last = corrections[-1] if corrections else None
    scores = last["after"]["scores"] if last else evaluation["scores"]
    comments = last["comments"] if last else {}
    return {"total": float(attempt["score"]), "passed": attempt["passed"], "passing_threshold": evaluation["passing_threshold"],
            "stages": [{"id": s, "name": STAGE_NAMES[s], "weight": evaluation["weights"][s], "score": scores.get(s),
                        "comment": comments.get(s, "")} for s in STAGES],
            "comment": last["comment"] if last else "", "corrected_at": last["created_at"] if last else None}


def withheld(attempt: dict) -> bool:
    """The student may not see the result of an exam before it is published."""
    return attempt.get("mode") == "exam" and not attempt.get("published_at")
