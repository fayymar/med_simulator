"""What a student can do: sign in, open cases, work on an attempt, read own results."""
import asyncio
import base64
from weakref import WeakValueDictionary

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import ai, auth, cases, config, db
from .evaluation import EVALUATOR_SYSTEM, evaluator_prompt
from .web import Throttle, as_text, as_uuid, limiter, read_json

router = APIRouter(prefix="/api")

CHAT_MAX_MESSAGES = 80          # system prompt + about 40 questions and answers
CHAT_MAX_TOTAL_CHARS = 40000
CHAT_MAX_QUESTION_CHARS = 6000
CHAT_MAX_STORED = 300           # after this the attempt accepts no more questions
ANSWER_MAX_CHARS = 20000
TOTAL_SECONDS = 25 * 60
# Said for the patient when the model gives no answer. It stays in the dialogue the
# model sees next, as it always has: see `provider_failures` in the golden tests.
NO_REPLY = "Sorry, I didn't catch that..."

chat_throttle = Throttle(limit=60, seconds=60)       # per attempt
start_throttle = Throttle(limit=config.STARTS_PER_HOUR, seconds=3600)  # per student
review_throttle = Throttle(limit=10, seconds=600)    # per attempt

# One change at a time per attempt: two tabs must not mix up a dialogue.
_locks = WeakValueDictionary()


def attempt_lock(attempt_id: str) -> asyncio.Lock:
    return _locks.setdefault(as_uuid(attempt_id, "attempt"), asyncio.Lock())


# ── Sign-in ──────────────────────────────────────────
async def signed_in(response: Response, student: dict, not_after: str = None) -> dict:
    await auth.open_session(response, student_id=student["id"], not_after=not_after)
    return {"login": student["login"], "must_change_password": False}


async def student_by_password(data: dict, password_field: str) -> dict:
    """Passwords work only until the student is given an access token."""
    student = await auth.find_by_password("students", data.get("login"), data.get(password_field))
    if await db.select_one("student_tokens", "id", student_id=db.eq(student["id"])):
        raise HTTPException(401, "This ID now signs in with an access token. Ask your instructor for it.")
    return student


@router.post("/login")
@limiter.limit("100/minute")
async def login(request: Request, response: Response):
    data = await read_json(request)
    if "token" in data:
        token = auth.normalize_token(data["token"])
        found = auth.TOKEN_REGEX.match(token) and await db.select_one(
            "student_tokens", "id,student_id,expires_at", token_hash=db.eq(auth.digest(token)), revoked_at="is.null")
        student = found and not auth.is_past(found["expires_at"]) and await db.select_one(
            "students", "id,login", id=db.eq(found["student_id"]), is_active="eq.true")
        if not student:
            raise HTTPException(401, "This access token is not valid. Check it or ask your instructor for a new one.")
        await db.update("student_tokens", {"last_used_at": auth.now().isoformat()}, id=db.eq(found["id"]))
        return await signed_in(response, student, not_after=found["expires_at"])

    student = await student_by_password(data, "password")
    if student.get("must_change_password"):
        return {"login": student["login"], "must_change_password": True}
    return await signed_in(response, student)


@router.post("/change-password")
@limiter.limit("100/minute")
async def change_password(request: Request, response: Response):
    data = await read_json(request)
    new_password = as_text(data.get("new_password"), "password", 200)
    if len(new_password) < 6:
        raise HTTPException(400, "The new password must be at least 6 characters")
    if new_password == data.get("old_password"):
        raise HTTPException(400, "The new password must differ from the old one")
    student = await student_by_password(data, "old_password")
    pwd_hash, salt = await run_in_threadpool(auth.hash_password, new_password)
    await db.update("students", {"password_hash": pwd_hash, "password_salt": salt, "must_change_password": False},
                    id=db.eq(student["id"]))
    await auth.close_all_sessions([student["id"]])
    return await signed_in(response, student)


@router.post("/logout")
async def logout(request: Request, response: Response):
    await auth.close_session(request, response, auth.STUDENT_COOKIE)
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    return {"login": (await auth.require_student(request))["login"]}


# ── Cases ────────────────────────────────────────────
@router.get("/cases")
async def list_cases(request: Request):
    student = await auth.require_student(request)
    return [{k: c[k] for k in ("id", "specialty", "teaser")} for c in await cases.list_for(student["organization_id"])]


async def open_version(student: dict, case_id) -> str:
    """The published version of a case this student may take."""
    for c in await cases.list_for(student["organization_id"]):
        if c["id"] == str(case_id):
            return c["version_id"]
    raise HTTPException(404, "Case not found")


@router.get("/cases/{case_id}")
async def case_intro(case_id: str, request: Request):
    student = await auth.require_student(request)
    return cases.intro(await cases.load(await open_version(student, case_id)))


# ── Working on an attempt ────────────────────────────
async def own_attempt(request: Request, attempt_id: str) -> dict:
    """The attempt, if it belongs to the student who is asking. Otherwise it does not exist for them."""
    student = await auth.require_student(request)
    attempt = await db.select_one("attempts", id=db.eq(as_uuid(attempt_id, "attempt")),
                                  student_id=db.eq(student["id"]))
    if not attempt:
        raise HTTPException(404, "Attempt not found")
    return attempt


async def open_attempt(request: Request, attempt_id: str) -> tuple:
    attempt = await own_attempt(request, attempt_id)
    if attempt["status"] != "in_progress":
        raise HTTPException(409, "This attempt is already finished")
    return attempt, await cases.load(attempt["case_version_id"])


@router.post("/attempts")
async def start_attempt(request: Request):
    student = await auth.require_student(request)
    start_throttle.check(student["id"])
    version_id = await open_version(student, (await read_json(request)).get("case_id"))
    case = await cases.load(version_id)
    [attempt] = await db.insert("attempts", {
        "student_id": student["id"], "organization_id": student["organization_id"], "case_version_id": version_id,
        "case_title": case["case_title"], "status": "in_progress", "started_at": auth.now().isoformat()})
    return {"attempt_id": attempt["id"], **cases.opening(case, attempt["id"])}


def new_questions(data: dict) -> list:
    raw = data.get("questions")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 20 or not all(isinstance(q, dict) for q in raw):
        raise HTTPException(400, "Invalid question")
    questions = [{"client_id": as_uuid(q.get("id"), "question"),
                  "content": as_text(q.get("text"), "question", CHAT_MAX_QUESTION_CHARS)} for q in raw]
    if not all(q["content"].strip() for q in questions) or len({q["client_id"] for q in questions}) < len(questions):
        raise HTTPException(400, "Invalid question")
    return questions


@router.post("/attempts/{attempt_id}/chat")
@limiter.limit("300/minute")
async def chat(attempt_id: str, request: Request):
    """Takes the questions the browser has had no answer to and returns the dialogue from the first of them on.

    Each question carries an ID made by the browser, so sending it again after a lost
    connection neither repeats it to the model nor loses the answer.
    """
    if not ai.patient_ready():
        raise HTTPException(500, "The AI service is not configured")
    questions = new_questions(await read_json(request))
    async with attempt_lock(attempt_id):
        attempt, case = await open_attempt(request, attempt_id)
        chat_throttle.check(attempt["id"])
        turns = await db.select("attempt_messages", "seq,role,content,client_id", attempt_id=db.eq(attempt["id"]),
                                order="seq")
        known = {t["client_id"] for t in turns}
        added = [{"attempt_id": attempt["id"], "seq": len(turns) + i, "role": "student", **q}
                 for i, q in enumerate(q for q in questions if q["client_id"] not in known)]
        if added:
            if len(turns) + len(added) >= CHAT_MAX_STORED:
                raise HTTPException(409, "No more questions can be asked in this attempt")
            turns += await db.insert("attempt_messages", added)
        if turns[-1]["role"] == "student":  # otherwise only the answer was lost on its way to the browser
            reply = await patient_answer(case, turns)
            turns += await db.insert("attempt_messages", [{
                "attempt_id": attempt["id"], "seq": len(turns), "role": "patient", "content": reply}])
    first = next(i for i, t in enumerate(turns) if t["client_id"] == questions[0]["client_id"])
    return {"turns": [{"role": t["role"], "text": t["content"]} for t in turns[first:]]}


async def patient_answer(case: dict, turns: list) -> str:
    messages = [{"role": "system", "content": cases.patient_prompt(case)},
                {"role": "assistant", "content": case["greeting"]}]
    messages += [{"role": "user" if t["role"] == "student" else "assistant", "content": t["content"]} for t in turns]
    if len(messages) > CHAT_MAX_MESSAGES or sum(len(m["content"]) for m in messages) > CHAT_MAX_TOTAL_CHARS:
        return NO_REPLY
    try:
        return await ai.patient_reply(messages) or NO_REPLY
    except ai.ConnectionLost:
        raise HTTPException(502, "Connection error. Please try again.")


@router.post("/attempts/{attempt_id}/orders")
async def order(attempt_id: str, request: Request):
    """Orders examinations or investigations and returns their results from the case."""
    data = await read_json(request)
    stage, keys = data.get("stage"), data.get("keys")
    if not isinstance(stage, str) or stage not in cases.LABELS or not isinstance(keys, list) or not keys \
            or not all(isinstance(k, str) and k in cases.LABELS[stage] for k in keys):
        raise HTTPException(400, "Unknown examination or investigation")
    keys = list(dict.fromkeys(keys))
    async with attempt_lock(attempt_id):
        attempt, case = await open_attempt(request, attempt_id)
        results = [cases.result(case, attempt["id"], stage, key) for key in keys]
        await db.insert("attempt_orders", [{
            "attempt_id": attempt["id"], "stage": stage, "item_key": r["key"], "label": r["label"],
            "available": r["available"]} for r in results], ignore_duplicates_on="attempt_id,stage,item_key")
    return {"results": results}


async def asset_response(attempt: dict, asset_id: str) -> Response:
    """An image, only if this attempt has opened it."""
    asset_id = as_uuid(asset_id, "image")
    if attempt["case_version_id"]:
        case = await cases.load(attempt["case_version_id"])
        orders = await db.select("attempt_orders", "stage,item_key", attempt_id=db.eq(attempt["id"]))
        if asset_id in cases.opened_assets(case, orders):
            asset = await db.select_one("case_assets", "mime_type,data_base64", id=db.eq(asset_id))
            return Response(base64.b64decode(asset["data_base64"]), media_type=asset["mime_type"])
    raise HTTPException(404, "Image not found")


@router.get("/attempts/{attempt_id}/assets/{asset_id}")
async def asset(attempt_id: str, asset_id: str, request: Request):
    return await asset_response(await own_attempt(request, attempt_id), asset_id)


def seconds(answers: dict) -> int:
    value = answers.get("duration_seconds")
    return max(0, min(value, TOTAL_SECONDS)) if type(value) is int else 0


@router.post("/attempts/{attempt_id}/finish")
async def finish(attempt_id: str, request: Request):
    """Saves the finished work. The AI review is a separate step, so its failure loses nothing."""
    data = await read_json(request)
    sent = {}
    for stage in cases.STAGES:
        sent[stage] = data.get(stage) or {}
        if not isinstance(sent[stage], dict):
            raise HTTPException(400, "Invalid answers")

    def text(stage: str, field: str) -> str:
        return as_text(sent[stage].get(field), "answer", ANSWER_MAX_CHARS)

    async with attempt_lock(attempt_id):
        attempt = await own_attempt(request, attempt_id)
        if attempt["status"] != "in_progress":  # sent twice: the first one counts
            return {"ok": True}
        case = await cases.load(attempt["case_version_id"])
        turns = await db.select("attempt_messages", "role,content", attempt_id=db.eq(attempt["id"]), order="seq")
        orders = await db.select("attempt_orders", "stage,label", attempt_id=db.eq(attempt["id"]), order="id")

        blocks = {stage: {"duration_seconds": seconds(sent[stage])} for stage in cases.STAGES}
        for stage, s in (case.get("stages") or {}).items():
            if s.get("question"):
                blocks[stage].update(task_question=s["question"], task_answer=text(stage, "task_answer"))
        blocks["anamnesis"]["transcript"] = [{"role": "patient", "text": case["greeting"]}] + [
            {"role": t["role"], "text": t["content"]} for t in turns]
        for stage in cases.LABELS:
            blocks[stage]["ordered"] = [o["label"] for o in orders if o["stage"] == stage]
        blocks["preliminary_diagnosis"]["text"] = text("preliminary_diagnosis", "text")
        for field in ("diagnosis", "treatment_plan"):
            blocks["final"][field] = text("final", field)

        await db.update("attempts", {
            "status": "submitted", "finished_at": auth.now().isoformat(), "blocks": blocks,
            "diagnosis": blocks["final"]["diagnosis"], "treatment_plan": blocks["final"]["treatment_plan"],
            "duration_seconds": min(TOTAL_SECONDS, sum(b["duration_seconds"] for b in blocks.values())),
        }, id=db.eq(attempt["id"]), status="eq.in_progress")
    return {"ok": True}


@router.post("/attempts/{attempt_id}/review")
async def review(attempt_id: str, request: Request):
    """The AI review of finished work. Can be asked for again until it succeeds."""
    async with attempt_lock(attempt_id):
        attempt = await own_attempt(request, attempt_id)
        if attempt["status"] == "in_progress":
            raise HTTPException(409, "This attempt is not finished yet")
        if attempt["status"] == "completed":
            return {"evaluation": attempt["evaluation"]}
        review_throttle.check(attempt["id"])
        case = await cases.load(attempt["case_version_id"])
        try:
            if not ai.evaluator_ready():
                raise ai.ReviewFailed
            evaluation = await ai.review([
                {"role": "system", "content": EVALUATOR_SYSTEM},
                {"role": "user", "content": evaluator_prompt(cases.evaluator_context(case), attempt["blocks"])}])
        except ai.ReviewFailed:
            raise HTTPException(502, "Your answers are saved, but the review is not ready. Please try again later.")
        await db.update("attempts", {"evaluation": evaluation, "status": "completed"},
                        id=db.eq(attempt["id"]), status="eq.submitted")
    return {"evaluation": evaluation}


# ── Own results ──────────────────────────────────────
RESULT_FIELDS = "id,case_title,status,finished_at,duration_seconds,diagnosis,treatment_plan,blocks,evaluation"


@router.get("/attempts")
async def history(request: Request):
    student = await auth.require_student(request)
    attempts = await db.select("attempts", "id,case_title,status,finished_at,duration_seconds",
                               student_id=db.eq(student["id"]), status="in.(submitted,completed)",
                               order="finished_at.desc")
    total_seconds = sum(a.get("duration_seconds") or 0 for a in attempts)
    return {"attempts": attempts,
            "stats": {"cases_completed": len(attempts), "total_practice_hours": round(total_seconds / 3600, 1)}}


@router.get("/attempts/{attempt_id}")
async def attempt_detail(attempt_id: str, request: Request):
    attempt = await own_attempt(request, attempt_id)
    if attempt["status"] == "in_progress":
        raise HTTPException(404, "Attempt not found")
    return {k: attempt.get(k) for k in RESULT_FIELDS.split(",")}


# ── Feedback ─────────────────────────────────────────
@router.post("/feedback")
@limiter.limit("30/minute")
async def submit_feedback(request: Request):
    student = await auth.require_student(request)
    data = await read_json(request)
    message = as_text(data.get("message"), "message", 100_000).strip()
    if not message:
        raise HTTPException(400, "Message cannot be empty")
    await db.insert("feedback", {"student_id": student["id"], "organization_id": student["organization_id"],
                                 "message": message[:5000], "page": as_text(data.get("page"), "page", 10_000)[:200]})
    return {"ok": True}
