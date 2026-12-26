"""What staff can do. An instructor sees one organisation, a super admin all of them."""
from collections import Counter
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import attempts as work, auth, cases, db, exams, grading, scoring, settings
from .authoring import STAGE_NAMES
from .student import RESULT_FIELDS, asset_response, correct_diagnosis
from .web import as_text, as_uuid, limiter, read_json

router = APIRouter(prefix="/api/admin")

MIN_PASSWORD = 10  # characters, for the staff
MAX_TOKENS_AT_ONCE = 100  # keeps database request addresses short


def public(staff: dict) -> dict:
    return {k: staff[k] for k in ("login", "role", "organization_id")}


@router.post("/login")
@limiter.limit("10/minute")
async def login(request: Request, response: Response):
    data = await read_json(request)
    staff = await auth.find_by_password("admins", data.get("login"), data.get("password"))
    if staff.get("must_change_password"):
        return {"login": staff["login"], "must_change_password": True}
    await auth.open_session(response, admin_id=staff["id"])
    return public(staff)


@router.post("/change-password")
@limiter.limit("10/minute")
async def change_password(request: Request, response: Response):
    """`{login, old_password, new_password}`: for all staff, also with a temporary password. Ends every other session."""
    data = await read_json(request)
    new_password = as_text(data.get("new_password"), "password", 200)
    if len(new_password) < MIN_PASSWORD:
        raise HTTPException(400, f"The new password must be at least {MIN_PASSWORD} characters")
    if new_password == data.get("old_password"):
        raise HTTPException(400, "The new password must differ from the old one")
    staff = await auth.find_by_password("admins", data.get("login"), data.get("old_password"))
    pwd_hash, salt = await run_in_threadpool(auth.hash_password, new_password)
    await auth.audit(staff, "own_password_changed", staff["organization_id"])
    # Not if the password was reset or the account switched off in the meantime.
    if not await db.update("admins", {"password_hash": pwd_hash, "password_salt": salt, "must_change_password": False},
                           id=db.eq(staff["id"]), password_hash=db.eq(staff["password_hash"]), is_active="eq.true"):
        raise HTTPException(409, "This account was changed at the same time. Please sign in again.")
    await db.update("sessions", {"revoked_at": auth.now().isoformat()}, admin_id=db.eq(staff["id"]), revoked_at="is.null")
    await auth.open_session(response, admin_id=staff["id"])
    return public(staff)


@router.post("/logout")
async def logout(request: Request, response: Response):
    await auth.close_session(request, response, auth.STAFF_COOKIE)
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    return public(await auth.require_staff(request))


def scope(staff: dict) -> dict:
    """The filter that keeps a list inside what this person may see."""
    if staff["role"] == auth.SUPER_ADMIN:
        return {}
    if not staff["organization_id"]:
        raise HTTPException(403, "This account has no organisation")
    return {"organization_id": db.eq(staff["organization_id"])}


async def scoped(staff: dict, table: str, row_id, name: str, columns: str = "*") -> dict:
    """One row, if it is inside this person's scope. Otherwise it does not exist for them."""
    row = await db.select_one(table, columns, id=db.eq(as_uuid(row_id, name)))
    if not row or not auth.may_access(staff, row["organization_id"]):
        raise HTTPException(404, f"{name.capitalize()} not found")
    return row


# ── Students ─────────────────────────────────────────
@router.get("/students")
async def students(request: Request):
    staff = await auth.require_staff(request)
    rows = await db.select("students", "id,login,must_change_password", order="login", **scope(staff))
    attempts = await db.select_all("attempts", "id,student_id,status", status="in.(submitted,completed)", voided_at="is.null",
                               **scope(staff))
    failed = {j["attempt_id"] for j in await db.select("grading_jobs", "attempt_id", state="eq.failed")}
    tokens = await db.select_all("student_tokens", "student_id,issued_at,expires_at,last_used_at,revoked_at")
    latest = {t["student_id"]: t for t in sorted(tokens, key=lambda t: t["issued_at"])}
    groups = await group_names([s["id"] for s in rows])
    counts = Counter(a["student_id"] for a in attempts)
    failures = Counter(a["student_id"] for a in attempts if a["status"] == "submitted" and a["id"] in failed)
    return [{
        "id": s["id"],
        "login": s["login"],
        "must_change_password": bool(s["must_change_password"]) and s["id"] not in latest,
        "cases_completed": counts[s["id"]],
        "reviews_failed": failures[s["id"]],
        "token": token_status(latest.get(s["id"])),
        "groups": groups.get(s["id"], []),
    } for s in rows]


async def group_names(student_ids: list) -> dict:
    """{student ID: [names of the groups]}"""
    members = await db.select_in("group_members", "student_id", student_ids)
    names = {g["id"]: g["name"] for g in await db.select_in("groups", "id", {m["group_id"] for m in members}, "id,name")}
    result = {}
    for m in sorted(members, key=lambda m: names[m["group_id"]]):
        result.setdefault(m["student_id"], []).append(names[m["group_id"]])
    return result


def token_status(token) -> dict:
    """The state of the latest token, never the token itself. None: the student still uses a password."""
    if not token:
        return None
    state = "revoked" if token["revoked_at"] else "expired" if auth.is_past(token["expires_at"]) else "active"
    return {"state": state, **{k: token[k] for k in ("issued_at", "expires_at", "last_used_at")}}


async def revoke_access(student_ids: list):
    # Tokens first: otherwise a sign-in between the two steps would survive.
    await db.update("student_tokens", {"revoked_at": auth.now().isoformat()},
                    student_id=db.is_in(student_ids), revoked_at="is.null")
    await auth.close_all_sessions(student_ids)


@router.post("/student-tokens")
@limiter.limit("20/minute")
async def issue_tokens(request: Request, response: Response):
    """Gives each student a new access token. The tokens are in this answer and nowhere else afterwards.

    A student's previous token, password and open sessions stop working.
    """
    staff = await auth.require_staff(request)
    ids = (await read_json(request)).get("student_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_TOKENS_AT_ONCE:
        raise HTTPException(400, f"Choose from 1 to {MAX_TOKENS_AT_ONCE} students")
    ids = list(dict.fromkeys(as_uuid(i, "student") for i in ids))
    found = await db.select("students", "id,login,organization_id", id=db.is_in(ids), order="login")
    if len(found) != len(ids) or not all(auth.may_access(staff, s["organization_id"]) for s in found):
        raise HTTPException(404, "Student not found")

    for organization_id in sorted({s["organization_id"] or "" for s in found}):
        logins = [s["login"] for s in found if (s["organization_id"] or "") == organization_id]
        await auth.audit(staff, "student_tokens_issued", organization_id or None, students=logins)
    await revoke_access(ids)
    issued = [(s, auth.make_student_token()) for s in found]
    now = auth.now()
    expires_at = (now + timedelta(days=await settings.value("student_token_days"))).isoformat()
    await db.insert("student_tokens", [{
        "student_id": s["id"], "token_hash": auth.digest(auth.normalize_token(token)), "issued_by": staff["id"],
        "issued_at": now.isoformat(), "expires_at": expires_at} for s, token in issued])
    groups = await group_names(ids)
    return {"expires_at": expires_at, "tokens": [
        {"login": s["login"], "groups": groups.get(s["id"], []), "token": token} for s, token in issued]}


@router.post("/students/{student_id}/revoke-token")
async def revoke_token(student_id: str, request: Request):
    staff = await auth.require_staff(request)
    student = await scoped(staff, "students", student_id, "student", "id,login,organization_id")
    await auth.audit(staff, "student_token_revoked", student["organization_id"], students=[student["login"]])
    await revoke_access([student["id"]])
    return {"ok": True}


@router.post("/students/{student_id}/reset-password")
@limiter.limit("20/minute")
async def reset_password(student_id: str, request: Request, response: Response):
    """For students who have not been given a token yet."""
    staff = await auth.require_staff(request)
    student = await scoped(staff, "students", student_id, "student", "id,login,organization_id")
    if await db.select_one("student_tokens", "id", student_id=db.eq(student["id"])):
        raise HTTPException(409, "This student signs in with an access token. Issue a new token instead.")
    await auth.audit(staff, "student_password_reset", student["organization_id"], students=[student["login"]])
    temp_password = auth.make_temp_password()
    pwd_hash, salt = await run_in_threadpool(auth.hash_password, temp_password)
    await db.update("students", {"password_hash": pwd_hash, "password_salt": salt, "must_change_password": True},
                    id=db.eq(student["id"]))
    await auth.close_all_sessions([student["id"]])
    return {"temp_password": temp_password}


# ── Attempts ─────────────────────────────────────────
@router.get("/students/{student_id}/attempts")
async def student_attempts(student_id: str, request: Request):
    staff = await auth.require_staff(request)
    student = await scoped(staff, "students", student_id, "student", "id,organization_id")
    rows = await db.select("attempts", "id,case_title,status,started_at,finished_at,duration_seconds,voided_at,"
                           "difficulty,allocation,score,passed,mode,published_at,exam_run_id,exam_case_id",
                           student_id=db.eq(student["id"]), order="started_at.desc", **scope(staff))
    places = await exams.places(rows)
    # Unfinished attempts from before phase 2 have no clock and never end: they are not shown.
    return [{**{k: v for k, v in a.items() if k not in ("allocation", "exam_run_id", "exam_case_id")},
             "exam": places.get(a["id"])} for a in rows
            if a["status"] != "in_progress" or work.has_clock(a)]


async def shown_to_student(attempt: dict) -> dict:
    """The results and images of a finished attempt. Attempts from before phase 1 have no case version to take them from."""
    if attempt["status"] == "in_progress" or not attempt["case_version_id"]:
        return {}
    orders = await db.select("attempt_orders", "stage,item_key,label", attempt_id=db.eq(attempt["id"]), order="id")
    return cases.for_staff(await cases.load(attempt["case_version_id"]), attempt, orders)


@router.get("/attempts/{attempt_id}")
async def attempt_detail(attempt_id: str, request: Request):
    staff = await auth.require_staff(request)
    attempt = await scoped(staff, "attempts", attempt_id, "attempt")
    corrections = await grading.revisions(attempt["id"])
    ids = {c["admin_id"] for c in corrections}
    logins = {a["id"]: a["login"] for a in await db.select("admins", "id,login", id=db.is_in(ids))} if ids else {}
    return {**{k: attempt.get(k) for k in (*RESULT_FIELDS.split(","), "started_at", "student_id")},
            "exam": (await exams.places([attempt])).get(attempt["id"]),
            "shown": await shown_to_student(attempt), "correct_diagnosis": await correct_diagnosis(attempt),
            "grade": grading.in_force(attempt, corrections),
            "revisions": [{**{k: c[k] for k in ("number", "created_at", "before", "after", "comments", "comment", "reason")},
                           "by": logins.get(c["admin_id"], "")} for c in corrections],
            "grading": await db.select_one("grading_jobs", "state,tries,due_at,last_error", attempt_id=db.eq(attempt["id"]))}


@router.post("/attempts/{attempt_id}/review-again")
async def review_again(attempt_id: str, request: Request):
    """Puts an evaluation that has failed for good into the queue again."""
    staff = await auth.require_staff(request)
    attempt = await scoped(staff, "attempts", attempt_id, "attempt", "id,organization_id,voided_at")
    if attempt["voided_at"] or not await grading.retry(attempt["id"]):
        raise HTTPException(409, "This review is not waiting for another try. Reload the page to see its state.")
    return {"ok": True}


@router.post("/attempts/{attempt_id}/grade")
async def correct_grade(attempt_id: str, request: Request):
    """`{number, scores: {stage: 0-100}, comments: {stage: text}, comment, reason}`: an instructor's correction.

    `number` is that of the last correction the instructor has seen (0: none). The total and the pass follow from the
    weights and the pass mark the attempt began with. The AI's evaluation and earlier corrections stay as they are.
    """
    staff = await auth.require_staff(request)
    data = await read_json(request)
    attempt = await scoped(staff, "attempts", attempt_id, "attempt")
    if attempt["status"] != "completed" or attempt["score"] is None or attempt["voided_at"]:
        raise HTTPException(409, "This attempt has no scores to correct")
    evaluation, corrections = attempt["evaluation"], await grading.revisions(attempt["id"])
    if data.get("number") != len(corrections):
        raise HTTPException(409, "A colleague has corrected this grade meanwhile. Reload the page to see it.")
    before = corrections[-1]["after"] if corrections else {k: evaluation[k] for k in ("scores", "total", "passed")}
    scores, comments = data.get("scores"), data.get("comments")
    if not isinstance(scores, dict) or set(scores) != set(before["scores"]) \
            or not all(type(s) in (int, float) and 0 <= s <= 100 and round(s, 1) == s for s in scores.values()):
        raise HTTPException(400, "Each stage needs a score from 0 to 100 with at most one decimal")
    if not isinstance(comments, dict) or not set(comments) <= set(STAGE_NAMES):
        raise HTTPException(400, "Invalid comments")
    comments = {stage: as_text(text, "comment", 5000).strip() for stage, text in comments.items()}
    reason = as_text(data.get("reason"), "reason", 2000).strip()
    if not reason:
        raise HTTPException(400, "Give a reason for the correction")
    after = {"scores": scores, **scoring.total(scores, evaluation["weights"], evaluation["passing_threshold"])}
    await db.call("revise_grade", p_attempt=attempt["id"], p_number=len(corrections) + 1, p_admin=staff["id"],
                  p_before=before, p_after=after, p_comments={s: t for s, t in comments.items() if t},
                  p_comment=as_text(data.get("comment"), "comment", 5000).strip(), p_reason=reason)
    return {"ok": True}


@router.post("/attempts/{attempt_id}/annul")
async def annul(attempt_id: str, request: Request):
    """After a technical failure: the attempt no longer counts, but everything in it is kept."""
    staff = await auth.require_staff(request)
    reason = as_text((await read_json(request)).get("reason"), "reason", 1000).strip()
    if not reason:
        raise HTTPException(400, "Give a reason")
    async with work.lock(as_uuid(attempt_id, "attempt")):
        attempt = await scoped(staff, "attempts", attempt_id, "attempt")
        if attempt.get("voided_at"):
            return {"ok": True}
        await auth.audit(staff, "attempt_annulled", attempt["organization_id"], attempt=attempt["id"], reason=reason)
        void = {"voided_at": auth.now().isoformat(), "voided_by": staff["id"], "void_reason": reason}
        if attempt["status"] == "in_progress":
            if not work.has_clock(attempt):
                raise HTTPException(409, "This attempt was started on an earlier version of the site")
            case = await cases.load(attempt["case_version_id"])
            await work.load_orders(attempt)
            now = auth.now()
            work.settle(attempt, case, now, grace=0)
            end = work.used(attempt, now)
            while attempt["stage"]:
                work.close_stage(attempt, case, end, "annulled")
            await work.save(attempt, case, **void)  # at once: otherwise the queue would evaluate it
        else:
            await db.update("attempts", void, id=db.eq(attempt["id"]))
        await db.update("grading_jobs", {"state": "cancelled"}, attempt_id=db.eq(attempt["id"]), state="in.(pending,failed)")
    return {"ok": True}


@router.get("/attempts/{attempt_id}/assets/{asset_id}")
async def asset(attempt_id: str, asset_id: str, request: Request):
    staff = await auth.require_staff(request)
    return await asset_response(await scoped(staff, "attempts", attempt_id, "attempt"), asset_id)


# ── Feedback ─────────────────────────────────────────
@router.get("/feedback")
async def feedback(request: Request):
    staff = await auth.require_staff(request)
    rows = await db.select("feedback", "id,student_id,message,page,status,created_at", order="created_at.desc",
                           **scope(staff))
    ids = sorted({r["student_id"] for r in rows if r["student_id"]})
    logins = {}
    for i in range(0, len(ids), 100):  # keeps the address short
        logins.update({s["id"]: s["login"] for s in await db.select("students", "id,login",
                                                                    id=db.is_in(ids[i:i + 100]))})
    return [{**r, "login": logins.get(r["student_id"], "")} for r in rows]


@router.put("/feedback/{feedback_id}/status")
async def feedback_status(feedback_id: str, request: Request):
    staff = await auth.require_staff(request)
    status = (await read_json(request)).get("status")
    if status not in ("new", "resolved"):
        raise HTTPException(400, "Unknown status")
    row = await scoped(staff, "feedback", feedback_id, "feedback", "id,organization_id")
    await db.update("feedback", {"status": status}, id=db.eq(row["id"]))
    return {"ok": True}
