"""What a student can do: sign in, open cases, work on an attempt, read own results."""
import base64
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import ai, attempts, auth, cases, catalogue, config, db, exams, grading
from .attempts import ANSWER_MAX_CHARS, TOTAL_SECONDS, Refused, lock
from .web import Throttle, as_text, as_uuid, limiter, read_json

router = APIRouter(prefix="/api")

CHAT_MAX_MESSAGES = 80          # system prompt + about 40 questions and answers
CHAT_MAX_TOTAL_CHARS = 40000
CHAT_MAX_QUESTION_CHARS = 6000
CHAT_MAX_STORED = 300           # after this the attempt accepts no more questions
# Said for the patient when the model gives no answer. It stays in the dialogue the
# model sees next, as it always has: see `provider_failures` in the golden tests.
NO_REPLY = "Sorry, I didn't catch that..."

chat_throttle = Throttle(limit=60, seconds=60)       # per attempt
start_throttle = Throttle(limit=config.STARTS_PER_HOUR, seconds=3600)  # per student
review_throttle = Throttle(limit=10, seconds=600)    # per attempt: asking for a failed review again
order_throttle = Throttle(limit=60, seconds=60)      # per attempt
save_throttle = Throttle(limit=300, seconds=60)       # per attempt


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
    return [{k: c[k] for k in ("id", "specialty", "teaser")} for c in await exams.practice_cases(student)]


async def open_case(student: dict, case_id) -> dict:
    """The case, if this student may practise it: its published version and the levels allowed."""
    for c in await exams.practice_cases(student):
        if c["id"] == str(case_id):
            return c
    raise HTTPException(404, "Case not found")


@router.get("/cases/{case_id}")
async def case_intro(case_id: str, request: Request):
    student = await auth.require_student(request)
    found = await open_case(student, case_id)
    unfinished = await unfinished_attempt(student, case_id)
    intro = cases.intro(await cases.load(found["version_id"]))
    return {**intro, "levels": [l for l in intro["levels"] if l["id"] in found["levels"]],
            "unfinished": unfinished and unfinished["id"]}


# ── Working on an attempt ────────────────────────────
async def own_attempt(request: Request, attempt_id: str) -> dict:
    """The attempt, if it belongs to the student who is asking. Otherwise it does not exist for them."""
    student = await auth.require_student(request)
    attempt = await db.select_one("attempts", id=db.eq(as_uuid(attempt_id, "attempt")),
                                  student_id=db.eq(student["id"]))
    if not attempt:
        raise HTTPException(404, "Attempt not found")
    return attempt


async def unfinished_attempt(student: dict, case_id: str):
    """The case may have been published anew since: the attempt goes on with the version it began with."""
    versions = await db.select("case_versions", "id", case_id=db.eq(case_id))
    return await db.select_one("attempts", student_id=db.eq(student["id"]), status="eq.in_progress", mode="eq.practice",
                               case_version_id=db.is_in([v["id"] for v in versions]), allocation="not.is.null",
                               order="started_at.desc")


async def ready(request: Request, attempt_id: str, data: dict, at, stage: str = None, strict: bool = True) -> tuple:
    """The student's unfinished attempt, brought up to date, and its case. Call it holding the attempt's lock.

    `at` is when the request arrived: waiting for the lock must not cost the student time.
    With `stage`, the attempt must be in that stage and not paused. `strict` refuses requests that
    arrive when the time of the stage has run out; only its last answers are let in a little later.
    """
    attempt = await own_attempt(request, attempt_id)
    if attempt["status"] != "in_progress":
        raise Refused("finished", "This attempt is already finished")
    case = await cases.load(attempt["case_version_id"])
    if not attempts.has_clock(attempt):  # started before phase 2, on a page that knows nothing of the clock
        return attempt, case
    await attempts.load_orders(attempt)
    if attempts.settle(attempt, case, at):
        await attempts.save(attempt, case)
        if attempt["status"] != "in_progress":
            raise Refused("finished", "The time for this case is up")
    if attempt["page_id"] != as_uuid(data.get("page"), "page"):
        raise Refused("elsewhere", "This case is open in another tab or on another device.")
    if (stage and attempt["stage"] != stage) or (strict and attempts.used(attempt, at) >= attempts.boundary(attempt)):
        raise Refused("stage", "This stage is closed")
    if stage and not attempt["clock_started_at"]:
        raise Refused("paused", "The case is paused")
    return attempt, case


def split_of_time(minutes) -> dict:
    """The student's split in seconds: whole minutes, at least one for each stage, 25 in total."""
    if not isinstance(minutes, dict) or set(minutes) != set(cases.STAGES) \
            or not all(type(m) is int and m >= 1 for m in minutes.values()) \
            or sum(minutes.values()) != cases.TOTAL_MINUTES:
        raise HTTPException(400, f"Split exactly {cases.TOTAL_MINUTES} minutes between the stages, at least 1 minute each")
    return {stage: minutes[stage] * 60 for stage in cases.STAGES}


@router.post("/attempts")
async def start_attempt(request: Request):
    """Starts a case. If the student has it unfinished, goes on with that attempt instead."""
    student = await auth.require_student(request)
    data = await read_json(request)
    if "minutes" not in data or "difficulty" not in data:  # a page opened before phase 3
        raise Refused("reload", "The site has been updated. Please reload the page.")
    allocation, page_id = split_of_time(data["minutes"]), as_uuid(data.get("page"), "page")
    if not isinstance(data["difficulty"], str) or data["difficulty"] not in cases.DIFFICULTY[cases.DIFFICULTY_VERSION]:
        raise HTTPException(400, "Choose a difficulty level")
    found = await open_case(student, data.get("case_id"))
    async with lock(f"start {student['id']}"):
        if unfinished := await unfinished_attempt(student, data["case_id"]):
            opened = await open_attempt(unfinished["id"], page_id)
            if opened["clock"]["status"] == "in_progress":
                return opened
        if data["difficulty"] not in found["levels"]:
            raise HTTPException(400, "This difficulty level is not open to you")
        start_throttle.check(student["id"])
        return await begin(student, found["version_id"], allocation, page_id, mode="practice",
                           difficulty=data["difficulty"], difficulty_version=int(cases.DIFFICULTY_VERSION))


async def begin(student: dict, version_id: str, allocation: dict, page_id: str, **values) -> dict:
    """Makes the attempt and starts its clock."""
    case, now = await cases.load(version_id), auth.now()
    [attempt] = await db.insert("attempts", {
        "student_id": student["id"], "organization_id": student["organization_id"], "case_version_id": version_id,
        "case_title": case["case_title"], "status": "in_progress", "page_id": page_id,
        "allocation": allocation, "stage": cases.STAGES[0], "started_at": now.isoformat(),
        "clock_started_at": now.isoformat(), "expires_at": (now + timedelta(seconds=TOTAL_SECONDS)).isoformat(), **values})
    return await attempts.state(attempt, case)


async def open_attempt(attempt_id: str, page_id: str) -> dict:
    """Gives the attempt to this page; other pages can no longer change it. The caller has checked the owner."""
    async with lock(attempt_id):
        attempt = await db.select_one("attempts", id=db.eq(attempt_id))
        if attempt["status"] != "in_progress":
            return await attempts.state(attempt, {})
        if not attempts.has_clock(attempt):
            raise Refused("old", "This attempt was started on an earlier version of the site and cannot be continued.")
        case = await cases.load(attempt["case_version_id"])
        await attempts.load_orders(attempt)
        attempts.settle(attempt, case, auth.now())
        attempt["page_id"] = page_id
        await attempts.save(attempt, case)
    return await attempts.state(attempt, case)


@router.post("/attempts/{attempt_id}/open")
async def reopen(attempt_id: str, request: Request):
    """Everything needed to go on after a reload, a lost connection or on another device."""
    attempt = await own_attempt(request, attempt_id)
    if attempt["status"] == "in_progress":
        await exams.refuse_during_exam(attempt)
    return await open_attempt(attempt["id"], as_uuid((await read_json(request)).get("page"), "page"))


@router.post("/attempts/{attempt_id}/answers")
async def save_answers(attempt_id: str, request: Request):
    """Autosave: `{stage, answers: {task: text}}`. With no answers it only tells the time left."""
    at, data, attempt_id = auth.now(), await read_json(request), as_uuid(attempt_id, "attempt")
    async with lock(attempt_id):
        attempt, case = await ready(request, attempt_id, data, at, data.get("stage"), strict=False)
        require_clock(attempt)
        save_throttle.check(attempt_id)
        if data.get("answers"):
            if not data.get("stage"):
                raise HTTPException(400, "Invalid answers")
            attempts.put_answers(attempt, case, data["answers"])
            await attempts.save(attempt, case)
    return {"clock": attempts.clock(attempt)}


def require_clock(attempt: dict):
    if not attempts.has_clock(attempt):
        raise Refused("old", "This attempt was started on an earlier version of the site.")


@router.post("/attempts/{attempt_id}/advance")
async def advance(attempt_id: str, request: Request):
    """Closes a stage, with its last answers, and returns the new state. Sending it again does nothing more."""
    at, data, attempt_id = auth.now(), await read_json(request), as_uuid(attempt_id, "attempt")
    stage = data.get("stage")
    if stage not in cases.STAGES:
        raise HTTPException(400, "Unknown stage")
    async with lock(attempt_id):
        try:
            attempt, case = await ready(request, attempt_id, data, at, stage, strict=False)
            require_clock(attempt)
            attempts.put_answers(attempt, case, data.get("answers") or {})
            used, end = attempts.used(attempt, at), attempts.boundary(attempt)
            missing = attempts.missing(attempt, case)
            if used >= end:
                attempts.close_stage(attempt, case, end, "timeout")
                attempts.settle(attempt, case, at)
            elif not missing:
                attempts.close_stage(attempt, case, used, "completed")
            await attempts.save(attempt, case)
            if attempt["stage"] == stage:
                raise Refused("missing", "Please complete every answer before you move on", 422, missing=missing)
        except Refused as refusal:
            if refusal.body["code"] not in ("finished", "stage"):
                raise
            attempt = await own_attempt(request, attempt_id)  # closed already: show where the attempt is now
            case = await cases.load(attempt["case_version_id"])
    return await attempts.state(attempt, case)


async def set_paused(attempt_id: str, request: Request, paused: bool) -> dict:
    at, data, attempt_id = auth.now(), await read_json(request), as_uuid(attempt_id, "attempt")
    async with lock(attempt_id):
        attempt, case = await ready(request, attempt_id, data, at)  # paused or not
        require_clock(attempt)
        if not paused:
            await exams.refuse_during_exam(attempt)
        if attempt["mode"] != "practice":
            raise Refused("no_pause", "An exam cannot be paused")
        if paused == bool(attempt["clock_started_at"]):  # otherwise it is so already
            if paused:
                if data.get("stage") == attempt["stage"]:
                    attempts.put_answers(attempt, case, data.get("answers") or {})
                attempt.update(active_seconds=attempts.used(attempt, at), clock_started_at=None)
            else:
                attempt["clock_started_at"] = auth.now().isoformat()
            await attempts.save(attempt, case)
    return {"clock": attempts.clock(attempt)}


@router.post("/attempts/{attempt_id}/pause")
async def pause(attempt_id: str, request: Request):
    """Practice only. Takes the last answers too: nothing can be saved while the clock is stopped."""
    return await set_paused(attempt_id, request, True)


@router.post("/attempts/{attempt_id}/resume")
async def resume(attempt_id: str, request: Request):
    return await set_paused(attempt_id, request, False)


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
    at, data, attempt_id = auth.now(), await read_json(request), as_uuid(attempt_id, "attempt")
    questions = new_questions(data)
    # The dialogue has its own lock: answers are saved while the patient is thinking.
    async with lock(f"chat {attempt_id}"):
        async with lock(attempt_id):
            attempt, case = await ready(request, attempt_id, data, at, "anamnesis")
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
    return {"turns": [{"role": t["role"], "text": t["content"]} for t in turns[first:]],
            "limit_reached": too_long(patient_messages(case, turns + [{"role": "student", "content": ""}]))}


def patient_messages(case: dict, turns: list) -> list:
    messages = [{"role": "system", "content": cases.patient_prompt(case)},
                {"role": "assistant", "content": case["greeting"]}]
    messages += [{"role": "user" if t["role"] == "student" else "assistant", "content": t["content"]} for t in turns]
    return messages


def too_long(messages: list) -> bool:
    return len(messages) > CHAT_MAX_MESSAGES or sum(len(m["content"]) for m in messages) > CHAT_MAX_TOTAL_CHARS


async def patient_answer(case: dict, turns: list) -> str:
    messages = patient_messages(case, turns)
    if too_long(messages):
        return NO_REPLY
    try:
        return await ai.patient_reply(messages) or NO_REPLY
    except ai.ConnectionLost:
        raise HTTPException(502, "Connection error. Please try again.")


@router.post("/attempts/{attempt_id}/orders")
async def order(attempt_id: str, request: Request):
    """Orders examinations or investigations and returns their results from the case.

    `keys` are items of the catalogue. `text` is a request in the student's own words: it is carried out if it is
    exactly the name of one item. If it may mean something in the catalogue, the answer is `choices` and nothing
    is ordered; with `as_written` the student has seen them and wants none.
    """
    at, data, attempt_id = auth.now(), await read_json(request), as_uuid(attempt_id, "attempt")
    stage = data.get("stage")
    if not isinstance(stage, str) or stage not in cases.LABELS:
        raise HTTPException(400, "Unknown examination or investigation")
    text, keys = None, data.get("keys")
    if "text" in data:
        text = " ".join(as_text(data["text"], "request", catalogue.REQUEST_MAX_CHARS).split())
        if not attempts.is_answered(text):
            raise HTTPException(400, "Write what you want to request")
        keys = catalogue.exact(stage, text)
    elif not isinstance(keys, list) or not keys \
            or not all(isinstance(k, str) and k in cases.LABELS[stage] for k in keys):
        raise HTTPException(400, "Unknown examination or investigation")
    keys = list(dict.fromkeys(keys))
    async with lock(attempt_id):
        attempt, case = await ready(request, attempt_id, data, at, stage)
        order_throttle.check(attempt_id)
        if text and len(keys) != 1:
            if not data.get("as_written"):
                other = next(s for s in cases.LABELS if s != stage)
                if not keys and catalogue.exact(other, text):
                    return {"results": [], "choices": [], "other_stage": other}
                if choices := keys or catalogue.similar(stage, text):
                    return {"results": [], "choices": choices}
            keys = [catalogue.OWN_WORDS + catalogue.normalise(text)]
        results = [cases.result(case, attempt["id"], stage, key, text) for key in keys]
        rows = [{"attempt_id": attempt["id"], "stage": stage, "item_key": r["key"], "label": r["label"],
                 "available": r["available"], "requested_as": text} for r in results]
        await db.insert("attempt_orders", rows, ignore_duplicates_on="attempt_id,stage,item_key")
    # The images just opened add their descriptions to the answers of the stage.
    return {"results": results, "tasks": cases.tasks(case, attempt, attempt.get("orders", []) + rows)[stage]}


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
    """Submits an attempt that was started before phase 2, from the page it was started on."""
    data, attempt_id = await read_json(request), as_uuid(attempt_id, "attempt")
    sent = {}
    for stage in cases.STAGES:
        sent[stage] = data.get(stage) or {}
        if not isinstance(sent[stage], dict):
            raise HTTPException(400, "Invalid answers")

    def text(stage: str, field: str) -> str:
        return as_text(sent[stage].get(field), "answer", ANSWER_MAX_CHARS)

    async with lock(attempt_id):
        attempt = await own_attempt(request, attempt_id)
        if attempt["status"] != "in_progress":  # sent twice: the first one counts
            return {"ok": True}
        if attempts.has_clock(attempt):
            raise Refused("reload", "The site has been updated. Please reload the page.")
        case = await cases.load(attempt["case_version_id"])
        blocks = attempts.record(case, *await attempts.dialogue_and_orders(attempt_id))
        for stage in cases.STAGES:
            blocks[stage]["duration_seconds"] = seconds(sent[stage])
        for stage, s in (case.get("stages") or {}).items():
            if s.get("question"):
                blocks[stage].update(task_question=s["question"], task_answer=text(stage, "task_answer"))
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
    """The result of finished work. The queue makes it; this waits a little, and the page asks again while it is `pending`.

    With `{retry: true}` an evaluation that has failed for good is put into the queue again.
    """
    attempt = await own_attempt(request, attempt_id)
    data = await read_json(request)
    if attempt["status"] == "in_progress":
        raise HTTPException(409, "This attempt is not finished yet")
    refuse_withheld(attempt)  # an exam: there is nothing to wait for
    await exams.refuse_during_exam(attempt)
    if attempt["status"] == "submitted":
        if attempt.get("voided_at"):
            raise HTTPException(409, "This attempt was annulled by an instructor")
        if data.get("retry") is True:
            review_throttle.check(attempt["id"])
            await grading.retry(attempt["id"])
        state = await grading.wait(attempt["id"])
        attempt = await own_attempt(request, attempt_id)
        if attempt["status"] == "submitted":
            if state == "failed":
                raise Refused("failed", "Your answers are saved, but the review could not be made. Please try again later.")
            raise Refused("pending", "Your answers are saved. The review is still being prepared.")
    refuse_withheld(attempt)  # an instructor may have corrected it meanwhile
    return {k: v for k, v in (await result(attempt)).items() if k in ("evaluation", "grade", "correct_diagnosis")}


def refuse_withheld(attempt: dict):
    if grading.withheld(attempt):
        raise Refused("withheld", "Your answers are saved. You will see the result when your instructor publishes it.")


# ── Exams ────────────────────────────────────────────
@router.get("/exams")
async def my_exams(request: Request):
    student = await auth.require_student(request)
    return [exams.for_student(*exam) for exam in await exams.of_student(student["id"])]


async def own_exam(student: dict, exam_id: str) -> tuple:
    found = await exams.of_student(student["id"], as_uuid(exam_id, "exam"))
    if not found:
        raise HTTPException(404, "Exam not found")
    return found[0]


@router.get("/exams/{exam_id}")
async def exam_intro(exam_id: str, request: Request):
    """The exam and the suggested split of the 25 minutes. Which patient comes is seen only after the start."""
    student = await auth.require_student(request)
    return {**exams.for_student(*await own_exam(student, exam_id)), "minutes": cases.DEFAULT_MINUTES}


@router.post("/exams/{exam_id}/start")
async def start_exam_case(exam_id: str, request: Request):
    """`{run, number, minutes, page}`: starts the case the student has been shown as the next one.

    If one is running, goes on with it. Sent twice, it makes one attempt: the database allows no second one.
    """
    student = await auth.require_student(request)
    data = await read_json(request)
    allocation, page_id = split_of_time(data.get("minutes")), as_uuid(data.get("page"), "page")
    async with lock(f"start {student['id']}"):
        session, exam_cases, planned = await own_exam(student, exam_id)
        # Also when its time is up: this submits the work.
        for attempt in (c["attempt"] for r in planned["runs"] for c in r["cases"] if c["attempt"]):
            if attempt["status"] == "in_progress":
                opened = await open_attempt(attempt["id"], page_id)
                if opened["clock"]["status"] == "in_progress":
                    return opened
        upcoming = planned["next"]
        if not upcoming:
            raise Refused("exam_closed", "No case can be started in this exam now")
        if (data.get("run"), data.get("number")) != (upcoming["run"], upcoming["number"]):
            raise Refused("exam_moved_on", "This exam has moved on. Please look at it again.")
        start_throttle.check(student["id"])
        if not upcoming["run_id"]:
            [run] = await db.insert("exam_runs", {"session_id": session["id"], "student_id": student["id"],
                                                  "number": upcoming["run"], "case_order": exams.new_order(session, exam_cases)})
            upcoming.update(run_id=run["id"], exam_case_id=run["case_order"][0])
        chosen = next(c for c in exam_cases if c["id"] == upcoming["exam_case_id"])
        return await begin(student, chosen["case_version_id"], allocation, page_id, mode="exam", exam_run_id=upcoming["run_id"],
                           exam_case_id=chosen["id"], difficulty=chosen["difficulty"], difficulty_version=chosen["difficulty_version"])


# ── Own results ──────────────────────────────────────
RESULT_FIELDS = "id,case_title,status,finished_at,duration_seconds,diagnosis,treatment_plan,blocks,evaluation,voided_at,void_reason,difficulty,mode,published_at"


@router.get("/attempts")
async def history(request: Request):
    student = await auth.require_student(request)
    finished = await db.select("attempts", "id,case_title,status,finished_at,duration_seconds,voided_at,difficulty,"
                               "mode,published_at,score,passed,exam_run_id,exam_case_id",
                               student_id=db.eq(student["id"]), status="in.(submitted,completed)",
                               order="finished_at.desc")
    places = await exams.places(finished)
    for a in finished:
        a["exam"] = places.get(a["id"])
        if grading.withheld(a):
            a.update(status="submitted", score=None, passed=None, case_title=hidden_title(a["exam"]))
        del a["exam_run_id"], a["exam_case_id"]
    counted = [a for a in finished if not a["voided_at"]]
    total_seconds = sum(a.get("duration_seconds") or 0 for a in counted)
    return {"attempts": finished, "unfinished": await unfinished_attempts(student),
            "stats": {"cases_completed": len(counted), "total_practice_hours": round(total_seconds / 3600, 1)}}


def hidden_title(place) -> str:
    """The title of a case names the diagnosis, so it is part of the result."""
    return f"{place['title']}, case {place['number']}" if place else "Exam case"


async def result(attempt: dict) -> dict:
    """The finished work with the grade in force. Who corrected it and why, and the AI's notes, are for the staff only."""
    corrections = await grading.revisions(attempt["id"]) if attempt.get("score") is not None else []
    shown = {k: attempt.get(k) for k in RESULT_FIELDS.split(",")}
    if (shown["evaluation"] or {}).get("criteria"):
        shown["evaluation"] = {**shown["evaluation"], "criteria": [
            {k: v for k, v in c.items() if k != "rationale"} for c in shown["evaluation"]["criteria"]]}
    return {**shown, "grade": grading.in_force(attempt, corrections), "correct_diagnosis": await correct_diagnosis(attempt)}


async def correct_diagnosis(attempt: dict):
    """The diagnosis of the attempt's own case version, once the work is evaluated. The caller has checked that the result is open.

    Not for an annulled attempt: the student may take the case again.
    """
    if attempt["status"] != "completed" or attempt.get("voided_at") or not attempt.get("case_version_id"):
        return None
    return (await cases.load(attempt["case_version_id"]))["correct_diagnosis"]


async def unfinished_attempts(student: dict) -> list:
    """Attempts to go on with. No case titles: they name the diagnosis."""
    rows = await db.select("attempts", student_id=db.eq(student["id"]), status="eq.in_progress",
                           allocation="not.is.null", order="started_at.desc")
    clocks = [(a, attempts.clock(a)) for a in rows]
    clocks = [(a, c) for a, c in clocks if c["total_left"] > 0]
    if not clocks:
        return []
    teasers = {v["id"]: v["teaser"] for v in await db.select(
        "case_versions", "id,teaser", id=db.is_in({a["case_version_id"] for a, _ in clocks}))}
    places = await exams.places([a for a, _ in clocks])
    return [{"id": a["id"], "exam": places.get(a["id"]), "teaser": teasers[a["case_version_id"]], "paused": c["paused"],
             "total_left": c["total_left"]} for a, c in clocks]


@router.get("/attempts/{attempt_id}")
async def attempt_detail(attempt_id: str, request: Request):
    attempt = await own_attempt(request, attempt_id)
    if attempt["status"] == "in_progress":
        raise HTTPException(404, "Attempt not found")
    if grading.withheld(attempt):
        place = (await exams.places([attempt])).get(attempt["id"])
        attempt.update(status="submitted", evaluation=None, case_title=hidden_title(place))
        return {**{k: attempt.get(k) for k in RESULT_FIELDS.split(",")}, "grade": None}
    await exams.refuse_during_exam(attempt)
    return await result(attempt)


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
