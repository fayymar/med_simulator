"""What staff can do with exams and with access to practice."""
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, HTTPException, Request

from . import attempts as work, auth, cases, db, exams
from .roster import organization_of, students_in
from .staff import scope, scoped
from .web import as_text, as_uuid, read_json

router = APIRouter(prefix="/api/admin")

LEVELS = tuple(l["id"] for l in cases.levels())
MAX_CASES = 10
LOCAL = "%Y-%m-%dT%H:%M"  # what a date field of a browser gives


# ── Practice ─────────────────────────────────────────
async def open_cases(organization_id: str) -> list:
    """Published cases of the organisation and the shared ones, with their titles."""
    listed = await cases.list_for(organization_id)
    versions = {v["id"]: v for v in await db.select_in("case_versions", "id", [c["version_id"] for c in listed],
                                                       "id,version,title,rubric")}
    return [{"id": c["id"], "version_id": c["version_id"], "version": versions[c["version_id"]]["version"],
             "title": versions[c["version_id"]]["title"],
             "has_rubric": bool((versions[c["version_id"]]["rubric"] or {}).get("criteria"))} for c in listed]


@router.get("/practice")
async def practice(request: Request):
    staff = await auth.require_staff(request)
    organization_id = organization_of(staff)
    rules = {r["case_id"]: r for r in await db.select("practice_access", organization_id=db.eq(organization_id))}
    default = {"access": "everyone", "group_ids": [], "student_ids": [], "levels": list(LEVELS)}
    return [{"id": c["id"], "title": c["title"], **{k: rules.get(c["id"], default)[k] for k in default}}
            for c in await open_cases(organization_id)]


@router.put("/practice/{case_id}")
async def set_practice(case_id: str, request: Request):
    """`{access: everyone | selected | nobody, group_ids, student_ids, levels}`. Attempts already begun go on."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    organization_id = organization_of(staff)
    if as_uuid(case_id, "case") not in {c["id"] for c in await cases.list_for(organization_id)}:
        raise HTTPException(404, "Case not found")
    if data.get("access") not in ("everyone", "selected", "nobody"):
        raise HTTPException(400, "Choose who may practise this case")
    levels = data.get("levels")
    if not isinstance(levels, list) or not levels or not all(l in LEVELS for l in levels):
        raise HTTPException(400, "Choose at least one level")
    values = {"access": data["access"], "levels": [l for l in LEVELS if l in levels], "group_ids": [], "student_ids": []}
    if data["access"] == "selected":
        values["student_ids"] = await students_in(organization_id, data.get("student_ids") or [])
        wanted = data.get("group_ids") or []
        if not isinstance(wanted, list) or len(wanted) > 500:
            raise HTTPException(400, "Invalid list of groups")
        values["group_ids"] = sorted({as_uuid(g, "group") for g in wanted})
        if len(await db.select_in("groups", "id", values["group_ids"], "id", organization_id=db.eq(organization_id))) \
                != len(values["group_ids"]):
            raise HTTPException(404, "Group not found")
        if not values["student_ids"] and not values["group_ids"]:
            raise HTTPException(400, "Choose groups or students, or close the case for everyone")
    await auth.audit(staff, "practice_access_changed", organization_id, case=case_id, **values)
    key = {"organization_id": organization_id, "case_id": str(case_id)}
    values.update(updated_at=auth.now().isoformat(), updated_by=staff["id"])
    if not await db.update("practice_access", values, **{k: db.eq(v) for k, v in key.items()}):
        await db.insert("practice_access", {**key, **values})
    return {"ok": True}


# ── Exams ────────────────────────────────────────────
@router.get("/exams")
async def all_exams(request: Request):
    staff = await auth.require_staff(request)
    sessions = await db.select("exam_sessions", order="opens_at.desc", **scope(staff))
    ids = [s["id"] for s in sessions]
    participants = await db.select_in("exam_participants", "session_id", ids, "session_id,student_id")
    begun = {(r["session_id"], r["student_id"]) for r in await db.select_in("exam_runs", "session_id", ids, "session_id,student_id")}
    exam_cases = await db.select_in("exam_cases", "session_id", ids, "session_id")

    def count(rows) -> Counter:
        return Counter(r["session_id"] for r in rows)
    students, cases_in = count(participants), count(exam_cases)
    started = Counter(session_id for session_id, _ in begun)
    return [{**{k: s[k] for k in ("id", "title", "status", "opens_at", "closes_at", "timezone")},
             "participants": students[s["id"]], "begun": started[s["id"]], "cases": cases_in[s["id"]]} for s in sessions]


@router.get("/exam-options")
async def options(request: Request):
    """What an exam can be made of."""
    staff = await auth.require_staff(request)
    return {"cases": await open_cases(organization_of(staff)), "levels": cases.levels(), "timezones": sorted(available_timezones())}


def moment(raw, zone: ZoneInfo, name: str) -> str:
    """A local time of the exam's time zone, as UTC."""
    try:
        local = datetime.strptime(raw, LOCAL)
        utc = local.replace(tzinfo=zone).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(400, f"Enter the {name} time")
    if utc.astimezone(zone).replace(tzinfo=None) != local:
        raise HTTPException(400, f"The {name} time does not exist: the clocks change at that hour")
    return utc.isoformat()


def local(timestamp: str, zone: str) -> str:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(ZoneInfo(zone)).strftime(LOCAL)


def time_zone(name) -> ZoneInfo:
    if not isinstance(name, str) or name not in available_timezones():
        raise HTTPException(400, "Choose a time zone")
    return ZoneInfo(name)


async def read_exam(data: dict, organization_id: str, pinned: dict) -> tuple:
    """(values, cases, student IDs) for `save_exam`. `pinned`: versions the exam already has, which may be archived by now."""
    title = " ".join(as_text(data.get("title"), "title", 200).split())
    if not title:
        raise HTTPException(400, "Give the exam a title")
    zone = time_zone(data.get("timezone"))
    values = {"title": title, "instructions": as_text(data.get("instructions"), "instructions", 5000).strip(),
              "opens_at": moment(data.get("opens_at"), zone, "opening"), "closes_at": moment(data.get("closes_at"), zone, "closing"),
              "timezone": zone.key, "case_order": data.get("case_order"), "attempt_limit": data.get("attempt_limit"),
              "locks_practice": data.get("locks_practice")}
    if values["closes_at"] <= values["opens_at"]:
        raise HTTPException(400, "The exam must close after it opens")
    if values["case_order"] not in ("fixed", "random") or type(values["locks_practice"]) is not bool:
        raise HTTPException(400, "Invalid settings")
    if type(values["attempt_limit"]) is not int or not 1 <= values["attempt_limit"] <= 20:
        raise HTTPException(400, "The number of attempts is from 1 to 20")
    chosen = data.get("cases")
    if not isinstance(chosen, list) or len(chosen) > MAX_CASES or not all(isinstance(c, dict) for c in chosen):
        raise HTTPException(400, f"An exam has at most {MAX_CASES} cases")
    published = {c["version_id"]: c["id"] for c in await cases.list_for(organization_id)}
    known, listed = {**{v: c["case_id"] for v, c in pinned.items()}, **published}, []
    for c in chosen:
        version_id, level = c.get("version_id"), c.get("difficulty")
        if not isinstance(version_id, str) or version_id not in known:
            raise HTTPException(400, "One of the cases is not published any more. Choose it again.")
        if level not in LEVELS:
            raise HTTPException(400, "Choose a level for each case")
        same = version_id in pinned and pinned[version_id]["difficulty"] == level
        listed.append({"case_version_id": version_id, "difficulty": level,
                       "difficulty_version": pinned[version_id]["difficulty_version"] if same else int(cases.DIFFICULTY_VERSION)})
    if len({known[c["case_version_id"]] for c in listed}) != len(listed):
        raise HTTPException(400, "Each case can be in an exam only once")
    return values, listed, await students_in(organization_id, data.get("student_ids"))


def confirm_seen(seen: list, data: dict):
    """The instructor must have seen who knows a case already before these students get the exam."""
    if seen and data.get("seen_confirmed") != exams.fingerprint(seen):
        raise work.Refused("seen_before", "Some of these students have taken these cases before", seen=seen,
                                 confirm=exams.fingerprint(seen))


@router.post("/exams")
async def create_exam(request: Request):
    staff = await auth.require_staff(request)
    organization_id = organization_of(staff)
    values, listed, students = await read_exam(await read_json(request), organization_id, {})
    await auth.audit(staff, "exam_created", organization_id, settings=values, cases=listed, students=students)
    return {"id": await db.call("save_exam", p_id=None, p_revision=0, p_organization=organization_id, p_admin=staff["id"],
                                p_values=values, p_cases=listed, p_students=students)}


def stop_if_changed(session: dict, data: dict):
    if session["status"] == "cancelled":
        raise HTTPException(409, "This exam is cancelled")
    if data.get("revision") != session["revision"]:
        raise HTTPException(409, "This exam was changed in another window. Reload the page.")


@router.put("/exams/{exam_id}")
async def save_exam(exam_id: str, request: Request):
    """The whole exam with the `revision` it was based on. An exam students already have changes for them at once."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    stop_if_changed(session, data)
    current = sorted(await db.select("exam_cases", session_id=db.eq(session["id"])), key=lambda c: c["position"])
    values, listed, students = await read_exam(data, session["organization_id"], {c["case_version_id"]: c for c in current})
    begun = {r["student_id"] for r in await db.select_all("exam_runs", "student_id", session_id=db.eq(session["id"]))}
    if begun:
        same = work.parse(session["opens_at"]) == work.parse(values["opens_at"]) \
            and all(session[k] == values[k] for k in ("case_order", "attempt_limit")) \
            and listed == [{k: c[k] for k in ("case_version_id", "difficulty", "difficulty_version")} for c in current]
        if not same:
            raise HTTPException(409, "Somebody has begun this exam: its cases, their order, the opening time and the number of "
                                     "attempts can no longer be changed")
        if not begun <= set(students):
            raise HTTPException(409, "Students who have begun cannot be taken off the exam")
    if session["status"] == "assigned":
        require_complete(listed, students)
        before = {p["student_id"] for p in await db.select_all("exam_participants", session_id=db.eq(session["id"]))}
        known = {c["case_id"] for c in current}
        chosen = await case_ids(listed)
        seen = await exams.seen_before(session["id"], students, chosen)
        # Warn about what is new: these students, or these cases.
        confirm_seen([s for s in seen if s["student_id"] not in before or s["case_id"] not in known], data)
    await auth.audit(staff, "exam_changed", session["organization_id"], exam=session["id"], settings=values, cases=listed,
                     students=students)
    await db.call("save_exam", p_id=session["id"], p_revision=session["revision"], p_organization=session["organization_id"],
                  p_admin=staff["id"], p_values=values, p_cases=listed, p_students=students)
    return {"ok": True}


async def case_ids(listed: list) -> list:
    return [v["case_id"] for v in await db.select_in("case_versions", "id", {c["case_version_id"] for c in listed}, "id,case_id")]


def require_complete(exam_cases: list, students: list):
    if not exam_cases or not students:
        raise HTTPException(400, "An exam needs at least one case and one student")


@router.post("/exams/{exam_id}/assign")
async def assign(exam_id: str, request: Request):
    """`{revision, seen_confirmed}`: gives a draft to its students."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    stop_if_changed(session, data)
    if session["status"] != "draft":
        raise HTTPException(409, "The students have this exam already")
    exam_cases = await db.select("exam_cases", session_id=db.eq(session["id"]))
    students = [p["student_id"] for p in await db.select_all("exam_participants", session_id=db.eq(session["id"]))]
    require_complete(exam_cases, students)
    if auth.is_past(session["closes_at"]):
        raise HTTPException(400, "The closing time has passed")
    seen = await exams.seen_before(session["id"], students, [c["case_id"] for c in exam_cases])
    confirm_seen(seen, data)
    await auth.audit(staff, "exam_assigned", session["organization_id"], exam=session["id"], seen_before=len(seen))
    return await change_status(session, "assigned")


@router.post("/exams/{exam_id}/cancel")
async def cancel(exam_id: str, request: Request):
    """No case can be started any more. Work already begun or done stays, and its results can be published."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    stop_if_changed(session, data)
    await auth.audit(staff, "exam_cancelled", session["organization_id"], exam=session["id"], title=session["title"])
    if session["status"] == "draft":  # nobody has seen it
        await db.delete("exam_sessions", id=db.eq(session["id"]), status="eq.draft", revision=db.eq(session["revision"]))
        return {"ok": True}
    return await change_status(session, "cancelled")


async def change_status(session: dict, status: str) -> dict:
    changed = await db.update("exam_sessions", {"status": status, "revision": session["revision"] + 1,
                                                "updated_at": auth.now().isoformat()},
                              id=db.eq(session["id"]), revision=db.eq(session["revision"]))
    if not changed:
        raise HTTPException(409, "This exam was changed in another window. Reload the page.")
    return {"ok": True}


async def progress(session: dict) -> tuple:
    """(cases, [(participant, plan)]) of an exam."""
    exam_cases = sorted(await db.select("exam_cases", session_id=db.eq(session["id"])), key=lambda c: c["position"])
    participants = await db.select_all("exam_participants", session_id=db.eq(session["id"]))
    runs = await db.select_all("exam_runs", session_id=db.eq(session["id"]))
    made = await db.select_in("attempts", "exam_run_id", [r["id"] for r in runs], exams.ATTEMPT_COLUMNS)
    jobs = {j["attempt_id"]: j["state"] for j in await db.select_in(
        "grading_jobs", "attempt_id", [a["id"] for a in made if a["status"] == "submitted"], "attempt_id,state")}
    at, runs_of, made_in = auth.now(), {}, {}
    for r in runs:
        runs_of.setdefault(r["student_id"], []).append(r)
    for a in made:
        made_in.setdefault(a["student_id"], []).append(a)
    return exam_cases, [(p, exams.plan(session, p, runs_of.get(p["student_id"], []), made_in.get(p["student_id"], []), at, jobs))
                        for p in participants]


@router.get("/exams/{exam_id}")
async def exam_detail(exam_id: str, request: Request):
    staff = await auth.require_staff(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    exam_cases, planned = await progress(session)
    versions = {v["id"]: v for v in await db.select_in("case_versions", "id", [c["case_version_id"] for c in exam_cases],
                                                       "id,version,title,status,rubric")}
    logins = {s["id"]: s["login"] for s in await db.select_in("students", "id", [p["student_id"] for p, _ in planned], "id,login")}

    def shown(attempt: dict) -> dict:
        return {k: attempt[k] for k in ("id", "score", "passed", "started_at", "finished_at", "published_at")}
    return {
        **{k: session[k] for k in ("id", "title", "instructions", "timezone", "case_order", "attempt_limit", "locks_practice",
                                   "status", "revision")},
        "opens_at": local(session["opens_at"], session["timezone"]), "closes_at": local(session["closes_at"], session["timezone"]),
        "closed": session["status"] == "cancelled" or auth.is_past(session["closes_at"]),
        "cases": [{"id": c["id"], "case_id": c["case_id"], "version_id": c["case_version_id"], "difficulty": c["difficulty"],
                   "title": v["title"], "version": v["version"], "archived": v["status"] == "archived",
                   "has_rubric": bool((v["rubric"] or {}).get("criteria"))}
                  for c in exam_cases for v in [versions[c["case_version_id"]]]],
        "participants": sorted(({
            "student_id": p["student_id"], "login": logins[p["student_id"]], "extra_runs": p["extra_runs"],
            "extended_until": p["extended_until"] and local(p["extended_until"], session["timezone"]),
            "state": plan["state"], "runs_left": plan["runs_left"],
            "runs": [{**r, "cases": [{**c, "attempt": c["attempt"] and shown(c["attempt"]), "voided": [shown(a) for a in c["voided"]]}
                                     for c in r["cases"]]} for r in plan["runs"]],
        } for p, plan in planned), key=lambda p: p["login"]),
        "seen_before": await exams.seen_before(session["id"], [p["student_id"] for p, _ in planned], [c["case_id"] for c in exam_cases]),
    }


@router.post("/exams/{exam_id}/participants/{student_id}")
async def allow_more(exam_id: str, student_id: str, request: Request):
    """`{extra_runs, extended_until, reason}`: after a technical failure, more attempts or a later end for one student."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    if session["status"] != "assigned":
        raise HTTPException(409, "The students do not have this exam")
    key = {"session_id": db.eq(session["id"]), "student_id": db.eq(as_uuid(student_id, "student"))}
    if not await db.select_one("exam_participants", **key):
        raise HTTPException(404, "Student not found")
    extra, reason = data.get("extra_runs"), as_text(data.get("reason"), "reason", 1000).strip()
    if type(extra) is not int or not 0 <= extra <= 20:
        raise HTTPException(400, "Extra attempts are from 0 to 20")
    if not reason:
        raise HTTPException(400, "Give a reason")
    until = moment(data["extended_until"], ZoneInfo(session["timezone"]), "closing") if data.get("extended_until") else None
    if until and work.parse(until) <= work.parse(session["closes_at"]):
        raise HTTPException(400, "The later end must be after the exam closes")
    await auth.audit(staff, "exam_exception", session["organization_id"], exam=session["id"], student=student_id, extra_runs=extra,
                     extended_until=until, reason=reason)
    await db.update("exam_participants", {"extra_runs": extra, "extended_until": until}, **key)
    return {"ok": True}


# ── Results ──────────────────────────────────────────
@router.post("/exams/{exam_id}/publish")
async def publish(exam_id: str, request: Request):
    """`{attempt_ids, early}`: shows these results to their students. Without `attempt_ids`, every result that is ready.

    While somebody can still start a case, `early` must say that this is wanted: the results contain the expected answers.
    """
    staff = await auth.require_staff(request)
    data = await read_json(request)
    session = await scoped(staff, "exam_sessions", exam_id, "exam")
    _, planned = await progress(session)
    ready = {c["attempt"]["id"] for _, plan in planned for r in plan["runs"] for c in r["cases"] if c["state"] == "review"}
    wanted = ready
    if "attempt_ids" in data:
        if not isinstance(data["attempt_ids"], list) or len(data["attempt_ids"]) > 1000:
            raise HTTPException(400, "Invalid list of results")
        wanted = {as_uuid(a, "attempt") for a in data["attempt_ids"]}
        if not wanted <= ready:
            raise HTTPException(409, "Some of these results are not ready or are published already. Reload the page.")
    if not wanted:
        raise HTTPException(409, "There are no results to publish")
    if data.get("early") is not True and any(plan["next"] or plan["current"] or plan["state"] == "assigned" for _, plan in planned):
        raise work.Refused("early", "Some students can still take this exam. The results show the expected answers.")
    wanted = sorted(wanted)
    await auth.audit(staff, "exam_results_published", session["organization_id"], exam=session["id"], attempts=wanted)
    now, published = auth.now().isoformat(), 0
    for i in range(0, len(wanted), 100):
        published += len(await db.update("attempts", {"published_at": now}, id=db.is_in(wanted[i:i + 100]), status="eq.completed",
                                         voided_at="is.null", published_at="is.null"))
    return {"published": published}
