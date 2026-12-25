"""Fake Supabase PostgREST and fake Groq for local tests.

Never talks to real services. Start with:
    uvicorn tests.fakes.fake_services:app --port 9001
Test-only endpoints: GET /_calls (bodies received by fake Groq),
GET /_db, POST /_reset.
"""
import hashlib
import json
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()
SCHEMA = "medsim_en"


def _hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100_000).hex()


def _seed():
    org = str(uuid.uuid4())
    db = {"organizations": [{"id": org, "slug": "default", "name": "Patient Simulator"}],
          "students": [], "admins": [], "attempts": [], "feedback": []}
    for i in range(1, 4):
        db["students"].append({
            "id": str(uuid.uuid4()), "organization_id": org, "login": f"STU-00{i}",
            "password_salt": "s", "password_hash": _hash("pass-word1", "s"),
            "must_change_password": False, "is_active": True})
    db["admins"].append({
        "id": str(uuid.uuid4()), "organization_id": org, "login": "ADM-01",
        "password_salt": "s", "password_hash": _hash("admin-pass", "s"), "is_active": True,
        "session_token": None, "session_expires_at": None})
    return db


DB = _seed()
CALLS = []


def _match(row, params):
    for k, v in params.items():
        if k in ("select", "order", "limit", "on_conflict"):
            continue
        op, _, val = v.partition(".")
        cell = row.get(k)
        cell_s = str(cell).lower() if isinstance(cell, bool) else str(cell)
        if op == "eq" and cell_s != val:
            return False
        if op == "in" and cell_s not in val.strip("()").split(","):
            return False
        if op == "gt" and not (cell is not None and str(cell) > val):
            return False
    return True


@app.api_route("/rest/v1/{table}", methods=["GET", "POST", "PATCH"])
async def rest(table: str, request: Request):
    if request.headers.get("accept-profile") != SCHEMA:
        return JSONResponse({"message": "wrong schema"}, status_code=400)
    params = dict(request.query_params)
    rows = DB.setdefault(table, [])
    if request.method == "GET":
        out = [r for r in rows if _match(r, params)]
        if params.get("select", "*") != "*":
            cols = params["select"].split(",")
            out = [{c: r.get(c) for c in cols} for r in out]
        if "limit" in params:
            out = out[:int(params["limit"])]
        return out
    body = await request.json()
    if request.method == "POST":
        row = {"id": str(uuid.uuid4()), "created_at": "2026-12-25T10:00:00Z", "status": "new", **body}
        rows.append(row)
        return JSONResponse([row], status_code=201)
    hit = [r for r in rows if _match(r, params)]
    for r in hit:
        r.update(body)
    return hit


@app.post("/groq")
async def groq(request: Request):
    body = await request.json()
    CALLS.append(body)
    if body.get("response_format"):
        content = json.dumps({"positive_points": ["Ordered plasma metanephrines."],
                              "negative_points": ["Did not order an aldosterone-renin ratio."]})
    else:
        last = body["messages"][-1]["content"].lower()
        content = "I don't smoke." if "smoke" in last else "I don't know."
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


@app.get("/_calls")
def calls():
    return CALLS


@app.get("/_db")
def db():
    return DB


@app.post("/_reset")
def reset():
    global DB
    DB = _seed()
    CALLS.clear()
    return {"ok": True}
