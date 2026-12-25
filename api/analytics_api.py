"""Analytics for the staff: figures, the attempts behind them, and files. An instructor sees one organisation."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import analytics, auth, cases, db, export
from .exam_api import progress, time_zone
from .staff import scope, scoped
from .web import as_uuid, limiter

router = APIRouter(prefix="/api/admin/analytics")

PAGE = 50
MAX_EXPORT = 10_000
SHOWN = ("id", "student_id", "login", "groups", "title", "version", "difficulty", "state", "started_at", "duration_seconds", "score",
         "passed", "corrected", "exam")


def one_of(query, name: str, allowed, default=None):
    value = query.get(name) or default
    if value is not None and value not in allowed:
        raise HTTPException(400, f"Unknown {name}")
    return value


def day(query, name: str, zone: ZoneInfo, add: int = 0):
    """The beginning of this day in the reader's time zone, as UTC."""
    if not (raw := query.get(name)):
        return None
    try:
        start = datetime.combine(date.fromisoformat(raw) + timedelta(days=add), datetime.min.time(), zone)
        return start.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise HTTPException(400, "Enter the dates as YYYY-MM-DD")


async def scope_of(staff: dict, query) -> dict:
    """The organisation filter. A super admin may choose one organisation, an instructor has the own one."""
    own = scope(staff)
    if not query.get("organization"):
        return own
    chosen = as_uuid(query["organization"], "organisation")
    if not auth.may_access(staff, chosen) or not await db.select_one("organizations", "id", id=db.eq(chosen)):
        raise HTTPException(404, "Organisation not found")
    return {"organization_id": db.eq(chosen)}


class Selection:
    """The attempts a request asks about, and everything around them."""

    async def read(self, staff: dict, query):
        self.zone, self.within = time_zone(query.get("tz") or "UTC"), await scope_of(staff, query)
        self.mode = one_of(query, "mode", ("practice", "exam"), "practice")
        self.described = [("Mode", self.mode)]
        filters, among, self.exam, self.participants = {**self.within, "mode": db.eq(self.mode)}, None, None, None

        since, until = day(query, "from", self.zone), day(query, "to", self.zone, 1)
        if since or until:
            filters["started_at"] = [*([f"gte.{since}"] if since else []), *([f"lt.{until}"] if until else [])]
            self.described.append(("Attempts begun", f"{query.get('from') or '...'} to {query.get('to') or '...'}"))
        if level := one_of(query, "level", analytics.LEVELS):
            filters["difficulty"] = db.eq(level)
            self.described.append(("Level", analytics.LEVELS[level]))
        if query.get("version"):
            filters["case_version_id"] = db.eq(as_uuid(query["version"], "version"))
        elif query.get("case"):
            versions = await db.select("case_versions", "id", case_id=db.eq(as_uuid(query["case"], "case")))
            if not versions:
                raise HTTPException(404, "Case not found")
            filters["case_version_id"] = db.is_in([v["id"] for v in versions])

        rows = await db.select_all("groups", "id,name", **self.within, order="name,id")
        groups = {g["id"]: {"name": g["name"], "student_ids": []} for g in rows}
        for m in await db.select_in("group_members", "group_id", groups):
            groups[m["group_id"]]["student_ids"].append(m["student_id"])
        group_of = {}
        for g in groups.values():
            for s in g["student_ids"]:
                group_of.setdefault(s, []).append(g["name"])

        only = None  # the students asked about; None: all of them
        if query.get("group"):
            if as_uuid(query["group"], "group") not in groups:
                raise HTTPException(404, "Group not found")
            groups = {query["group"]: groups[query["group"]]}
            only = set(groups[query["group"]]["student_ids"])
            self.described.append(("Group", groups[query["group"]]["name"]))
        if query.get("student"):
            student = await scoped(staff, "students", query["student"], "student", "id,login,organization_id")
            only = {student["id"]} if only is None else only & {student["id"]}
            self.described.append(("Student", student["login"]))
        if query.get("exam"):
            if self.mode != "exam":
                raise HTTPException(400, "Choose the mode “exam” to see an exam")
            self.exam = await scoped(staff, "exam_sessions", query["exam"], "exam")
            self.described.append(("Exam", self.exam["title"]))
            self.participants = [(p, plan) for p, plan in (await progress(self.exam))[1] if only is None or p["student_id"] in only]
            among = ("exam_run_id", [r["id"] for _, plan in self.participants for r in plan["runs"]])
        elif only is not None:
            among = ("student_id", only)

        self.rows = await analytics.load(filters, among, group_of)
        if one_of(query, "attempts", ("all", "latest"), "all") == "latest":
            self.rows = analytics.latest(self.rows)
            self.described.append(("Attempts", "the latest one of each student at each case"))
        if query.get("version") or query.get("case"):
            self.described.append(("Case", "; ".join(sorted({f"{r['title']}, version {r['version']}" for r in self.rows})) or "no attempts"))

        if self.participants is not None:
            self.enrolled = [p["student_id"] for p, _ in self.participants]
        else:
            known = await db.select_all("students", "id,is_active", **self.within)
            begun = {r["student_id"] for r in self.rows}
            self.enrolled = [s["id"] for s in known if (only is None or s["id"] in only) and (s["is_active"] or s["id"] in begun)]
        self.groups = groups
        return self

    def narrow(self, query) -> list:
        """The attempts of the list and the files: also by status, and those behind one figure of the page."""
        rows = self.rows
        if state := one_of(query, "status", analytics.STATES):
            rows = [r for r in rows if r["state"] == state]
            self.described.append(("Status", analytics.STATES[state]))
        if criterion := query.get("missed"):
            rows = [r for r in rows if r["state"] != "voided" and any(c["id"] == criterion and c["result"] == "not_met" for c in r["criteria"])]
            self.described.append(("Criterion not met", criterion[:50]))
        if query.get("omitted"):
            stage, _, task = query["omitted"].partition(".")
            rows = [r for r in rows if r["state"] in analytics.FINISHED and analytics.is_omitted(r, stage, task)]
            self.described.append(("Answer missing", query["omitted"][:100]))
        return rows


async def selection(request: Request) -> tuple:
    staff = await auth.require_staff(request)
    return staff, await Selection().read(staff, request.query_params)


@router.get("/options")
async def options(request: Request):
    """What can be chosen in the filters."""
    staff = await auth.require_staff(request)
    within = await scope_of(staff, request.query_params)
    organizations = await db.select("organizations", "id,name", order="name") if staff["role"] == auth.SUPER_ADMIN else []
    # Cases of the organisation and the shared ones, with every version students can have taken.
    owner = within.get("organization_id", "").removeprefix("eq.")
    known = {c["id"]: c for c in await db.select_all("cases", "id,organization_id,sort_order")
             if not owner or c["organization_id"] in (None, owner)}
    versions = sorted((v for v in await db.select_all("case_versions", "id,case_id,version,title,status", status="in.(published,archived)")
                       if v["case_id"] in known), key=lambda v: (known[v["case_id"]]["sort_order"], v["case_id"], -v["version"]))
    return {
        "organizations": organizations,
        "groups": await db.select_all("groups", "id,name", **within, order="name,id"),
        "students": await db.select_all("students", "id,login", **within, order="login"),
        "versions": [{k: v[k] for k in ("id", "case_id", "version", "title")} for v in versions],
        "levels": cases.levels(), "states": analytics.STATES,
        "exams": await db.select_all("exam_sessions", "id,title,opens_at", **within, status="in.(assigned,cancelled)", order="opens_at.desc,id")}


@router.get("")
@limiter.limit("60/minute")
async def figures(request: Request):
    _, chosen = await selection(request)
    result = await run_in_threadpool(analytics.summary, chosen.rows, chosen.enrolled, chosen.groups, chosen.zone)
    states = {}
    for _, plan in chosen.participants or []:
        states[plan["state"]] = states.get(plan["state"], 0) + 1
    return {"mode": chosen.mode, **result, "participants": states if chosen.exam else None}


@router.get("/attempts")
@limiter.limit("60/minute")
async def attempts(request: Request):
    """`page` from 1. The filters are those of the figures, and also `status`, `missed` and `omitted`."""
    raw = request.query_params.get("page") or "1"
    if not raw.isascii() or not raw.isdigit() or not 1 <= len(raw) <= 6 or int(raw) < 1:
        raise HTTPException(400, "Invalid page")
    _, chosen = await selection(request)
    rows, start = chosen.narrow(request.query_params), (int(raw) - 1) * PAGE
    return {"total": len(rows), "page": int(raw), "pages": max(1, -(-len(rows) // PAGE)),
            "attempts": [{**{k: r[k] for k in SHOWN}, "critical": sum(c["critical"] for c in r["criteria"]),
                          "missing": sum(len(s["missing"]) for s in r["stages"].values()) if r["state"] != "in_progress" else 0}
                         for r in rows[start:start + PAGE]]}


FILES = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


@router.get("/export.{kind}")
@limiter.limit("20/minute")
async def download(kind: str, request: Request):
    """The attempts of the list as a file, all pages of it."""
    if kind not in FILES:
        await auth.require_staff(request)
        raise HTTPException(404, "Not found")
    staff, chosen = await selection(request)
    rows = chosen.narrow(request.query_params)
    if len(rows) > MAX_EXPORT:
        raise HTTPException(400, f"These are {len(rows)} attempts, and a file holds at most {MAX_EXPORT}. Choose a shorter period.")
    await auth.audit(staff, "attempts_exported", chosen.within.get("organization_id", "").removeprefix("eq.") or None, file=kind,
                     attempts=len(rows), filters=dict(chosen.described))
    if kind == "csv":
        body = await run_in_threadpool(lambda: export.to_csv(export.attempts_table(rows, chosen.zone)))
    else:
        body = await run_in_threadpool(export.to_xlsx, rows, chosen.zone, chosen.described)
    return Response(body, media_type=FILES[kind], headers={"Content-Disposition": f'attachment; filename="attempts-{chosen.mode}.{kind}"'})
