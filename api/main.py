"""Backend for the English version of the patient simulator (branch `en`).

Students and instructors sign in with issued IDs (STU-001, ADM-01, ...) and
passwords. No personal data is stored. Accounts are created with
api/tools/generate_accounts.py.
"""
from fastapi import FastAPI, Request, HTTPException
from uuid import UUID
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from datetime import datetime, timedelta
from urllib.parse import quote as urlquote
import anthropic
import hashlib
import hmac
import httpx
import json
import os
import re
import secrets

app = FastAPI()

def client_ip(request: Request) -> str:
    # Render sits behind a proxy: without this every visitor would share one
    # address and one rate-limit bucket.
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or get_remote_address(request)


# Limits are per address. A whole class may sit behind one university address,
# so they are generous; passwords are random, so brute force is not a concern.
limiter = Limiter(key_func=client_ip)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    # Sites allowed to call the API (comma-separated in ALLOWED_ORIGINS).
    allow_origins=[o.strip() for o in os.environ.get(
        "ALLOWED_ORIGINS", "https://fayymar.github.io"
    ).split(",") if o.strip()],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
    return response


GROQ_KEY = os.environ.get("GROQ_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")
SUPABASE_SCHEMA = os.environ.get("SUPABASE_SCHEMA", "medsim_en")
GROQ_URL = os.environ.get("GROQ_URL", "https://api.groq.com/openai/v1/chat/completions")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY")
HAIKU_MODEL = os.environ.get("HAIKU_MODEL", "claude-haiku-5-5")


def ai_provider(name: str) -> str:
    """AI_PROVIDER switches everything; PATIENT_AI / EVALUATOR_AI override one part."""
    value = (os.environ.get(name) or os.environ.get("AI_PROVIDER") or "groq").strip().lower()
    if value not in ("groq", "haiku"):
        # Stops the start: on Render the previous version keeps running.
        raise RuntimeError(f"{name} / AI_PROVIDER must be 'groq' or 'haiku', got '{value}'")
    return value


PATIENT_AI = ai_provider("PATIENT_AI")
EVALUATOR_AI = ai_provider("EVALUATOR_AI")


def ai_key(provider: str):
    return ANTHROPIC_KEY if provider == "haiku" else GROQ_KEY


async def ask_haiku(messages: list, *, effort: str, max_tokens: int, timeout: int, schema: dict = None) -> str:
    """Sends a system + dialogue list to Claude Haiku. Returns "" if there is no complete answer."""
    system, dialogue = messages[0]["content"], messages[1:]
    # The dialogue opens with the patient's greeting, but this API requires the
    # first turn to come from the user.
    if dialogue and dialogue[0]["role"] == "assistant":
        dialogue = [{"role": "user", "content": "Hello."}] + dialogue
    output_config = {"effort": effort}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    async with anthropic.AsyncAnthropic(api_key=ANTHROPIC_KEY, timeout=timeout, max_retries=1) as client:
        response = await client.messages.create(
            model=HAIKU_MODEL,
            system=system,
            messages=dialogue,
            max_tokens=max_tokens,  # includes hidden reasoning
            output_config=output_config,
        )
    if response.stop_reason != "end_turn":  # refused or cut off
        return ""
    return "".join(block.text for block in response.content if block.type == "text")

# Issued IDs: STU-001, ADM-01, ... (letters, digits and a dash)
LOGIN_REGEX = re.compile(r"^[A-Z]{2,5}-\d{1,5}$")
# No look-alike characters (0/O, 1/l/I) so a password is easy to read out.
TEMP_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
ADMIN_SESSION_DAYS = 30


def supabase_headers():
    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation",
        "Accept-Profile": SUPABASE_SCHEMA,
        "Content-Profile": SUPABASE_SCHEMA,
    }
    # New Supabase secret keys (sb_secret_...) go only in apikey;
    # the legacy service_role JWT also needs Authorization.
    if SUPABASE_KEY and not SUPABASE_KEY.startswith("sb_"):
        headers["Authorization"] = f"Bearer {SUPABASE_KEY}"
    return headers


def rest(path: str) -> str:
    return f"{SUPABASE_URL}/rest/v1/{path}"


def normalize_login(raw) -> str:
    return re.sub(r"\s+", "", str(raw or "")).upper()


def hash_password(password: str, salt: str = None) -> tuple:
    if salt is None:
        salt = secrets.token_hex(16)
    pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return pwd_hash, salt


def password_matches(password: str, record: dict) -> bool:
    if not record.get("password_hash") or not record.get("password_salt"):
        return False
    check, _ = hash_password(password, record["password_salt"])
    return hmac.compare_digest(check, record["password_hash"])


def make_temp_password() -> str:
    raw = "".join(secrets.choice(TEMP_PASSWORD_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


# ── HEALTH ──────────────────────────────────────────
@app.get("/health")
@app.head("/health")
def health():
    return {"status": "ok"}


@app.get("/api/db-ping")
async def db_ping():
    """Touches the database so Supabase does not pause the free project."""
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(rest("organizations?select=id&limit=1"), headers=supabase_headers())
    return {"ok": resp.status_code == 200}


# ── AI PATIENT PROXY ─────────────────────────────────
# The browser sends only the conversation. Model and parameters are fixed here,
# so nobody can use the Groq key for other models or long, costly requests.
CHAT_MODEL = os.environ.get("CHAT_MODEL", GROQ_MODEL)
CHAT_MAX_MESSAGES = 80          # system prompt + about 40 questions and answers
CHAT_MAX_MESSAGE_CHARS = 6000   # the system prompt is about 3,000 characters
CHAT_MAX_TOTAL_CHARS = 40000


def clean_chat_messages(raw):
    if not isinstance(raw, list) or not raw or len(raw) > CHAT_MAX_MESSAGES:
        raise HTTPException(400, "Invalid conversation")
    messages, total = [], 0
    for i, m in enumerate(raw):
        if not isinstance(m, dict):
            raise HTTPException(400, "Invalid conversation")
        role, content = m.get("role"), m.get("content")
        allowed = ("system",) if i == 0 else ("user", "assistant")
        if role not in allowed or not isinstance(content, str) or len(content) > CHAT_MAX_MESSAGE_CHARS:
            raise HTTPException(400, "Invalid conversation")
        total += len(content)
        messages.append({"role": role, "content": content})
    if total > CHAT_MAX_TOTAL_CHARS:
        raise HTTPException(400, "Conversation is too long")
    return messages


@app.post("/api/chat")
@limiter.limit("300/minute")
async def chat_proxy(request: Request):
    if not ai_key(PATIENT_AI):
        return JSONResponse({"error": "API key not configured"}, status_code=500)
    body = await request.json()
    messages = clean_chat_messages(body.get("messages") if isinstance(body, dict) else None)
    if PATIENT_AI == "haiku":
        try:
            reply = await ask_haiku(messages, effort="low", max_tokens=2000, timeout=30)
        except anthropic.APIStatusError as e:
            return JSONResponse({"error": "AI service error"}, status_code=e.status_code)
        except anthropic.APIConnectionError:
            return JSONResponse({"error": "AI service error"}, status_code=502)
        return {"choices": [{"message": {"role": "assistant", "content": reply}}]}
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"},
            json={
                "model": CHAT_MODEL,
                "messages": messages,
                "temperature": 0.4,
                # A patient answers in 1–3 sentences: no need for long hidden reasoning.
                "reasoning_effort": "low",
                "max_completion_tokens": 600,
            }
        )
    try:
        data = response.json()
    except ValueError:
        return JSONResponse({"error": "AI service error"}, status_code=502)
    if response.status_code != 200:
        return JSONResponse({"error": "AI service error"}, status_code=response.status_code)
    reply = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return {"choices": [{"message": {"role": "assistant", "content": reply}}]}


# ── STUDENT LOGIN ────────────────────────────────────
async def find_student(client, login: str):
    resp = await client.get(
        rest(f"students?login=eq.{urlquote(login, safe='')}&is_active=eq.true"),
        headers=supabase_headers()
    )
    rows = resp.json() if resp.status_code == 200 else []
    return rows[0] if rows else None


@app.post("/api/login")
@limiter.limit("100/minute")
async def login(request: Request):
    data = await request.json()
    login_id = normalize_login(data.get("login"))
    password = data.get("password") or ""
    if not LOGIN_REGEX.match(login_id):
        raise HTTPException(400, "Enter your ID, for example STU-001")

    async with httpx.AsyncClient(timeout=10) as client:
        student = await find_student(client, login_id)
    if not student or not password_matches(password, student):
        raise HTTPException(401, "Wrong ID or password")

    return {
        "student_id": student["id"],
        "login": student["login"],
        "must_change_password": bool(student.get("must_change_password")),
    }


@app.post("/api/change-password")
@limiter.limit("100/minute")
async def change_password(request: Request):
    data = await request.json()
    login_id = normalize_login(data.get("login"))
    old_password = data.get("old_password") or ""
    new_password = data.get("new_password") or ""

    if len(new_password) < 6:
        raise HTTPException(400, "The new password must be at least 6 characters")
    if new_password == old_password:
        raise HTTPException(400, "The new password must differ from the old one")

    async with httpx.AsyncClient(timeout=10) as client:
        student = await find_student(client, login_id) if LOGIN_REGEX.match(login_id) else None
        if not student or not password_matches(old_password, student):
            raise HTTPException(401, "Wrong ID or password")
        pwd_hash, salt = hash_password(new_password)
        upd = await client.patch(
            rest(f"students?id=eq.{student['id']}"),
            headers=supabase_headers(),
            json={"password_hash": pwd_hash, "password_salt": salt, "must_change_password": False}
        )
    if upd.status_code not in (200, 204):
        raise HTTPException(500, "Could not change the password")
    return {"ok": True}


# ── FINISH ATTEMPT: EVALUATE + SAVE ──────────────────
EVALUATOR_SYSTEM = """You are an experienced clinical instructor at a medical school. You are reviewing a student's work on a clinical case that went through 5 stages: history taking, physical examination, preliminary diagnosis, ordering labs/investigations, final diagnosis and treatment plan.

You will receive the CORRECT DIAGNOSIS AND RATIONALE in the case data below.

Review the student's work and return ONLY valid JSON with no explanation before or after, strictly in the following format:

{
  "positive_points": [<array of strings — what was done correctly, specific, referencing the stage>],
  "negative_points": [<array of strings — what was missed or done incorrectly, specific>]
}

Rules:
- Do NOT assign any scores, percentages, or numeric grades. Only substantive review.
- positive_points and negative_points must be specific and explain EXACTLY WHY (not generic phrases).
- Each point is a separate string, 1 sentence.
- Base your review ONLY on this case's data. Do not add general recommendations unrelated to it.
- Do NOT evaluate spelling or grammar — only clinical content.
- If a stage was not completed by the student (empty) — mention this in negative_points.
- The case data lists everything the patient knows. If information is not in the case and the patient answered "I don't know", do NOT penalise the student for not finding it out and do not demand it.
- Materials shown to the student automatically do NOT count as investigations ordered or missed by them. The student already knows the information in them — do not demand it in the history.
- Before saying the student did not mention something, re-read all of their answers, including stage task answers; do not contradict them.
- If a stage had a written task, assess the answer against the case key points.
- Respond entirely in English."""

EVALUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "positive_points": {"type": "array", "items": {"type": "string"}},
        "negative_points": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["positive_points", "negative_points"],
    "additionalProperties": False,
}


async def request_evaluation(messages: list) -> str:
    """Returns the evaluator's raw JSON text."""
    if EVALUATOR_AI == "haiku":
        try:
            return await ask_haiku(messages, effort="medium", max_tokens=16000, timeout=60, schema=EVALUATION_SCHEMA)
        except anthropic.APIError:
            raise HTTPException(502, "Review failed: the AI service is unavailable")
    async with httpx.AsyncClient(timeout=60) as client:
        groq_resp = await client.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"},
            json={
                "model": GROQ_MODEL,
                "messages": messages,
                "response_format": {"type": "json_object"},
                "temperature": 0.3
            }
        )
    if groq_resp.status_code != 200:
        raise HTTPException(502, "Review failed: the AI service is unavailable")
    return groq_resp.json()["choices"][0]["message"]["content"]


@app.post("/api/finish-attempt")
async def finish_attempt(request: Request):
    if not ai_key(EVALUATOR_AI):
        raise HTTPException(500, "API key not configured")

    data = await request.json()
    try:
        student_id = str(UUID(str(data.get("student_id", ""))))
    except ValueError:
        raise HTTPException(400, "student_id is required")

    case_title = data.get("case_title") or "Case"
    case_context = data.get("case_context", "")
    blocks = data.get("blocks", {})
    duration_seconds = data.get("duration_seconds", 0)

    empty = "(empty, student did not complete)"
    not_specified = "(not specified)"

    def fmt_transcript(block):
        msgs = block.get("transcript", [])
        return "\n".join(f"{m.get('role','?')}: {m.get('text','')}" for m in msgs) or empty

    def fmt_task(block):
        q = (block.get("task_question") or "").strip()
        if not q:
            return ""
        a = (block.get("task_answer") or "").strip() or not_specified
        return f"\nStage task: {q}\nStudent's answer: {a}"

    def fmt_list(block, none_text):
        items = block.get("ordered", [])
        return ", ".join(items) if items else none_text

    anamnesis = blocks.get("anamnesis", {})
    exam = blocks.get("exam", {})
    prelim = blocks.get("preliminary_diagnosis", {})
    labs = blocks.get("labs", {})
    final = blocks.get("final", {})

    prompt = f"""CASE DATA:
{case_context}

═══ STAGE 1: HISTORY TAKING ═══
{fmt_transcript(anamnesis)}{fmt_task(anamnesis)}

═══ STAGE 2: PHYSICAL EXAMINATION (selected items) ═══
{fmt_list(exam, '(nothing selected)')}{fmt_task(exam)}

═══ STAGE 3: PRELIMINARY DIAGNOSIS ═══
{prelim.get('text') or not_specified}{fmt_task(prelim)}

═══ STAGE 4: ORDERED LABS/INVESTIGATIONS ═══
{fmt_list(labs, '(nothing ordered)')}{fmt_task(labs)}

═══ STAGE 5: FINAL DIAGNOSIS AND TREATMENT PLAN ═══
Diagnosis: {final.get('diagnosis') or not_specified}
Treatment plan: {final.get('treatment_plan') or not_specified}{fmt_task(final)}

Evaluate the student's work across all 5 stages according to the instructions."""

    try:
        evaluation = json.loads(await request_evaluation([
            {"role": "system", "content": EVALUATOR_SYSTEM},
            {"role": "user", "content": prompt}
        ]))
    except (KeyError, json.JSONDecodeError, IndexError):
        evaluation = {"positive_points": [], "negative_points": ["Failed to automatically review the attempt."]}

    async with httpx.AsyncClient(timeout=10) as client:
        st = await client.get(rest(f"students?id=eq.{student_id}&select=organization_id"), headers=supabase_headers())
        students = st.json() if st.status_code == 200 else []
        if not students:
            raise HTTPException(404, "Student not found")
        save_resp = await client.post(
            rest("attempts"),
            headers=supabase_headers(),
            json={
                "student_id": student_id,
                "organization_id": students[0]["organization_id"],
                "case_title": case_title,
                "finished_at": datetime.utcnow().isoformat(),
                "diagnosis": final.get("diagnosis"),
                "treatment_plan": final.get("treatment_plan"),
                "blocks": blocks,
                "evaluation": evaluation,
                "duration_seconds": duration_seconds
            }
        )
    saved = save_resp.json() if save_resp.status_code in (200, 201) else None
    return {"evaluation": evaluation, "attempt_id": saved[0]["id"] if saved else None}


# ── STUDENT: ATTEMPTS ────────────────────────────────
@app.get("/api/attempt-detail")
async def attempt_detail(attempt_id: UUID):
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(rest(f"attempts?id=eq.{attempt_id}&select=*"), headers=supabase_headers())
    results = resp.json() if resp.status_code == 200 else []
    if not results:
        raise HTTPException(404, "Attempt not found")
    return results[0]


@app.get("/api/student-history")
async def student_history(student_id: UUID):
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(
            rest(f"attempts?student_id=eq.{student_id}&order=finished_at.desc"
                 "&select=id,case_title,diagnosis,finished_at,duration_seconds"),
            headers=supabase_headers()
        )
    attempts = resp.json() if resp.status_code == 200 else []
    total_seconds = sum(a.get("duration_seconds") or 0 for a in attempts)
    return {
        "attempts": attempts,
        "stats": {
            "cases_completed": len(attempts),
            "total_practice_hours": round(total_seconds / 3600, 1) if total_seconds else 0
        }
    }


# ── ADMIN AUTH ───────────────────────────────────────
async def require_admin(request: Request) -> dict:
    """Checks the Authorization: Bearer <token> header and returns the admin row."""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(401, "Instructor sign-in required")
    token = auth_header[7:]
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(
            rest(f"admins?session_token=eq.{urlquote(token, safe='')}&is_active=eq.true"),
            headers=supabase_headers()
        )
    admins = resp.json() if resp.status_code == 200 else []
    if not admins or not admins[0].get("session_expires_at"):
        raise HTTPException(401, "Session is not valid, please sign in again")
    admin = admins[0]
    expires_at = datetime.fromisoformat(admin["session_expires_at"].replace("Z", "+00:00"))
    if datetime.now(expires_at.tzinfo) > expires_at:
        raise HTTPException(401, "Session expired, please sign in again")
    return admin


@app.post("/api/admin-login")
@limiter.limit("10/minute")
async def admin_login(request: Request):
    data = await request.json()
    login_id = normalize_login(data.get("login"))
    password = data.get("password") or ""
    if not LOGIN_REGEX.match(login_id):
        raise HTTPException(401, "Wrong ID or password")

    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(
            rest(f"admins?login=eq.{urlquote(login_id, safe='')}&is_active=eq.true"),
            headers=supabase_headers()
        )
        admins = resp.json() if resp.status_code == 200 else []
        if not admins or not password_matches(password, admins[0]):
            raise HTTPException(401, "Wrong ID or password")
        admin = admins[0]
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.utcnow() + timedelta(days=ADMIN_SESSION_DAYS)).isoformat()
        await client.patch(
            rest(f"admins?id=eq.{admin['id']}"),
            headers=supabase_headers(),
            json={"session_token": token, "session_expires_at": expires_at}
        )
    return {
        "admin_id": admin["id"],
        "login": admin["login"],
        "organization_id": admin["organization_id"],
        "token": token
    }


@app.get("/api/admin/students")
async def admin_students(organization_id: UUID, request: Request):
    admin = await require_admin(request)
    if str(admin["organization_id"]) != str(organization_id):
        raise HTTPException(403, "No access to this organisation")

    async with httpx.AsyncClient(timeout=10) as client:
        students = (await client.get(
            rest(f"students?organization_id=eq.{organization_id}&select=id,login,must_change_password&order=login"),
            headers=supabase_headers()
        )).json()
        attempts = (await client.get(
            rest(f"attempts?organization_id=eq.{organization_id}&select=student_id"),
            headers=supabase_headers()
        )).json()

    counts = {}
    for a in attempts:
        counts[a.get("student_id")] = counts.get(a.get("student_id"), 0) + 1
    return [{
        "id": s["id"],
        "login": s["login"],
        "must_change_password": bool(s.get("must_change_password")),
        "cases_completed": counts.get(s["id"], 0)
    } for s in students]


@app.get("/api/admin/student-attempts")
async def admin_student_attempts(student_id: UUID, request: Request):
    admin = await require_admin(request)
    async with httpx.AsyncClient(timeout=10) as client:
        st = (await client.get(rest(f"students?id=eq.{student_id}&select=organization_id"), headers=supabase_headers())).json()
        if not st or str(st[0]["organization_id"]) != str(admin["organization_id"]):
            raise HTTPException(403, "No access to this student")
        resp = await client.get(
            rest(f"attempts?student_id=eq.{student_id}&order=finished_at.desc&select=id,case_title,finished_at,duration_seconds"),
            headers=supabase_headers()
        )
    return resp.json() if resp.status_code == 200 else []


@app.post("/api/admin/reset-student-password")
@limiter.limit("20/minute")
async def admin_reset_student_password(request: Request):
    admin = await require_admin(request)
    data = await request.json()
    try:
        student_id = str(UUID(str(data.get("student_id", ""))))
    except ValueError:
        raise HTTPException(400, "Invalid student_id")

    async with httpx.AsyncClient(timeout=10) as client:
        st = (await client.get(rest(f"students?id=eq.{student_id}&select=id,organization_id"), headers=supabase_headers())).json()
        if not st or str(st[0]["organization_id"]) != str(admin["organization_id"]):
            raise HTTPException(403, "No access to this student")
        temp_password = make_temp_password()
        pwd_hash, salt = hash_password(temp_password)
        upd = await client.patch(
            rest(f"students?id=eq.{student_id}"),
            headers=supabase_headers(),
            json={"password_hash": pwd_hash, "password_salt": salt, "must_change_password": True}
        )
    if upd.status_code not in (200, 204):
        raise HTTPException(500, "Could not reset the password")
    return {"temp_password": temp_password}


# ── FEEDBACK ─────────────────────────────────────────
@app.post("/api/feedback")
@limiter.limit("30/minute")
async def submit_feedback(request: Request):
    data = await request.json()
    message = (data.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "Message cannot be empty")
    student_id = data.get("student_id")
    try:
        student_id = str(UUID(str(student_id))) if student_id else None
    except ValueError:
        student_id = None
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(
            rest("feedback"),
            headers=supabase_headers(),
            json={"student_id": student_id, "message": message[:5000], "page": (data.get("page") or "")[:200]}
        )
    if resp.status_code not in (200, 201):
        raise HTTPException(500, "Could not save feedback")
    return {"ok": True}


@app.get("/api/feedback")
async def list_feedback(request: Request):
    await require_admin(request)
    async with httpx.AsyncClient(timeout=10) as client:
        fb = await client.get(rest("feedback?order=created_at.desc&select=*"), headers=supabase_headers())
        rows = fb.json() if fb.status_code == 200 else []
        ids = sorted({r["student_id"] for r in rows if r.get("student_id")})
        logins = {}
        if ids:
            st = await client.get(rest(f"students?id=in.({','.join(ids)})&select=id,login"), headers=supabase_headers())
            logins = {s["id"]: s["login"] for s in (st.json() if st.status_code == 200 else [])}
    for r in rows:
        r["login"] = logins.get(r.get("student_id"), "")
    return rows


@app.put("/api/feedback/{feedback_id}/status")
async def update_feedback_status(feedback_id: UUID, request: Request):
    await require_admin(request)
    data = await request.json()
    status = "resolved" if data.get("status") == "resolved" else "new"
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.patch(
            rest(f"feedback?id=eq.{feedback_id}"),
            headers=supabase_headers(),
            json={"status": status}
        )
    return {"ok": resp.status_code in (200, 204)}


# ── SITE (served by the same service: one URL for pages and API) ──
SITE_DIR = Path(__file__).resolve().parent.parent
PAGES = {"index.html", "exam.html", "admin.html"}

for folder in ("cases", "images"):
    if (SITE_DIR / folder).is_dir():
        app.mount(f"/{folder}", StaticFiles(directory=SITE_DIR / folder), name=folder)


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
