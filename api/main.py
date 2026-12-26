"""Backend for the English version of the patient simulator (branch `en`).

Students sign in with a personal access token (or, until they get one, an issued ID
and password), instructors with an ID and password. No personal data is stored.

    web.py         request bodies and rate limits      cases.py       case content and what may be shown
    auth.py        sessions, roles, audit              ai.py          calls to the AI providers
    student.py     student API                         evaluation.py  the evaluator's instructions
    staff.py       instructor API                      db.py          Supabase
    editor.py      case editor API                     authoring.py   rules for cases and rubrics
    word.py        reads Word files                    importer.py    turns them into drafts
    attempts.py    clock, stages and saved work        grading.py     queue of AI evaluations
    roster.py      groups, new IDs, CSV files          exams.py       rules of exams and practice
    exam_api.py    staff API of exams and practice
    analytics.py   figures for the staff               analytics_api.py  their API
    export.py      CSV and Excel files
    system.py      super admin API                     settings.py    settings changed on the site
    scoring.py     points and scores by a rubric       quotes.py      checks what the AI quotes
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from . import ai, analytics_api, attempts, db, editor, exam_api, grading, roster, staff, student, system
from .web import limiter

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    watchers = [asyncio.create_task(attempts.watch()), asyncio.create_task(grading.watch())]
    yield
    for watcher in watchers:
        watcher.cancel()
    await grading.stop()
    await db.client.aclose()
    await ai.client.aclose()


# No public API documentation: it would list every address.
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    # The pages keep their scripts and handlers inline, hence 'unsafe-inline'. Nothing
    # may be loaded from or sent to another site.
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
                               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
}


@app.middleware("http")
async def protect(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin \
            and urlsplit(origin).netloc != request.headers.get("host"):
        response = JSONResponse({"detail": "Requests from other sites are not allowed"}, status_code=403)
    else:
        response = await call_next(request)
    response.headers.update(HEADERS)
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    return response


@app.exception_handler(db.DatabaseError)
async def database_error(request: Request, error: db.DatabaseError):
    log.error("Database: %s", error)
    if error.conflict:
        return JSONResponse({"detail": "This was changed at the same time elsewhere. Please try again."}, status_code=409)
    return JSONResponse({"detail": "The database is not available. Please try again in a minute."}, status_code=503)


@app.exception_handler(attempts.Refused)
async def refused(request: Request, error: attempts.Refused):
    return JSONResponse(error.body, status_code=error.status)


# ── Health ───────────────────────────────────────────
@app.get("/health")
@app.head("/health")
def health():
    return {"status": "ok"}


@app.get("/api/db-ping")
async def db_ping():
    """Touches the database so Supabase does not pause the free project."""
    try:
        await db.select("organizations", "id", limit="1")
    except db.DatabaseError:
        return {"ok": False}
    return {"ok": True}


app.include_router(student.router)
app.include_router(staff.router)
app.include_router(editor.router)
app.include_router(roster.router)
app.include_router(exam_api.router)
app.include_router(analytics_api.router)
app.include_router(system.router)

# ── Pages (served by the same service: one address for pages and API) ──
# Case files and images are not served: they contain the answers.
SITE_DIR = Path(__file__).resolve().parent.parent
PAGES = {"index.html", "exam.html", "admin.html", "cases.html", "exams.html", "groups.html", "analytics.html", "system.html", "password.html", "grade.js", "grade.css", "staff.js", "staff.css"}


@app.get("/")
@app.head("/")
def site_root():
    return FileResponse(SITE_DIR / "index.html")


@app.get("/{page}")
@app.head("/{page}")
def site_page(page: str):
    if page not in PAGES:
        raise HTTPException(404, "Not found")
    return FileResponse(SITE_DIR / page)
