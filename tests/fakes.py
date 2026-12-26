"""Local stand-ins for Groq and Supabase. Nothing here talks to the internet."""
import copy
import itertools
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit


DROP = object()  # scripted answer: close the connection without responding


class _Server:
    """A small HTTP server on a free local port, running in a thread."""

    def __init__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                answer = owner.handle(self.command, self.path, dict(self.headers), raw)
                if answer is DROP:
                    self.close_connection = True
                    return
                status, payload = answer
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PATCH = do_DELETE = _handle

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


DEFAULT_EVALUATION = {
    "positive_points": ["Stage 1: asked about the main complaint."],
    "negative_points": ["Stage 5: no follow-up plan was given."],
}


class FakeGroq(_Server):
    """Records every request exactly as the backend sent it and replays scripted replies.

    A scripted reply is a string (the answer), or a (status, body) pair where
    body is a dict or raw bytes, or DROP, for provider failures. It may also be a
    function that makes one of these from the body of the request.
    """

    def __init__(self):
        self.reset()
        super().__init__()

    def reset(self):
        self.patient_requests = []
        self.evaluator_requests = []
        self.patient_replies = []
        self.evaluator_reply = json.dumps(DEFAULT_EVALUATION)

    def handle(self, method, path, headers, raw):
        body = json.loads(raw)
        record = {"method": method, "path": path, "headers": headers, "body": body}
        # Only the evaluator asks for JSON output; everything else is the patient.
        if "response_format" in body:
            self.evaluator_requests.append(record)
            reply = self.evaluator_reply
        else:
            self.patient_requests.append(record)
            reply = self.patient_replies.pop(0) if self.patient_replies else "I don't know, doctor."
        if callable(reply):
            reply = reply(body)
        if isinstance(reply, tuple) or reply is DROP:
            return reply
        return 200, {"choices": [{"message": {"role": "assistant", "content": reply}}]}


class FakeSupabase(_Server):
    """The small part of PostgREST the backend uses: eq/in/is filters, order, select, insert, patch."""

    # Columns that must be unique together, as in api/migrations.
    UNIQUE = {
        "organizations": [], "students": [("login",)], "admins": [("login",)], "attempts": [], "feedback": [],
        "student_tokens": [("token_hash",)], "sessions": [("token_hash",)], "audit_log": [], "system_settings": [],
        "cases": [("slug",)], "case_versions": [("case_id", "version")],
        "case_assets": [("case_version_id", "source_path")],
        "attempt_messages": [("attempt_id", "seq"), ("attempt_id", "client_id")],
        "attempt_orders": [("attempt_id", "stage", "item_key")],
        "grading_jobs": [("attempt_id",)], "grade_revisions": [("attempt_id", "number")],
        "groups": [("organization_id", "name")], "group_members": [("group_id", "student_id")],
        "practice_access": [("organization_id", "case_id")], "exam_sessions": [], "exam_cases": [("session_id", "position"), ("session_id", "case_id")],
        "exam_participants": [("session_id", "student_id")], "exam_runs": [("session_id", "student_id", "number")],
    }
    DEFAULTS = {
        "attempts": {"status": "completed", "case_version_id": None, "evaluation": None, "blocks": {}, "mode": "practice",
                     "allocation": None, "stage": None, "active_seconds": 0, "clock_started_at": None, "expires_at": None,
                     "stage_log": {}, "answers": {}, "page_id": None, "revision": 0, "finished_at": None,
                     "voided_at": None, "voided_by": None, "void_reason": None, "difficulty": None, "difficulty_version": None,
                     "score": None, "passed": None, "published_at": None, "exam_run_id": None, "exam_case_id": None},
        "admins": {"must_change_password": False, "is_active": True},
        "feedback": {"status": "new", "organization_id": None},
        "student_tokens": {"revoked_at": None, "last_used_at": None},
        "sessions": {"revoked_at": None, "student_id": None, "admin_id": None},
        "cases": {"organization_id": None, "is_active": True},
        "case_versions": {"status": "draft", "title": "", "specialty": "", "teaser": "", "rubric": None, "import_report": None,
                          "change_notes": "", "revision": 0, "updated_at": None, "updated_by": None,
                          "content_approved_at": None, "content_approved_by": None, "rubric_approved_at": None,
                          "rubric_approved_by": None, "published_at": None, "published_by": None},
        "attempt_messages": {"client_id": None},
        "attempt_orders": {"requested_as": None},
        "grading_jobs": {"state": "pending", "tries": 0, "last_error": None},
        "exam_sessions": {"status": "draft", "revision": 0},
        "exam_participants": {"extra_runs": 0, "extended_until": None},
    }

    def __init__(self):
        self.reset()
        super().__init__()

    def reset(self):
        self.tables = {name: [] for name in self.UNIQUE}
        self.schemas_used = set()
        self.fail_inserts_into = set()
        self.fail_updates_of = set()
        self._ids = itertools.count(1)

    def _matches(self, row, filters):
        for column, condition in filters:
            op, _, value = condition.partition(".")
            actual = row.get(column)
            actual = str(actual).lower() if isinstance(actual, bool) else str(actual)
            if op == "eq":
                if actual != value:
                    return False
            elif op == "in":
                if actual not in value.strip("()").split(","):
                    return False
            elif condition == "is.null":
                if row.get(column) is not None:
                    return False
            elif condition == "not.is.null":
                if row.get(column) is None:
                    return False
            elif op == "lt" and column == "id":
                if not row["id"] < int(value):
                    return False
            elif op in ("lt", "gte"):  # used for timestamps
                if row.get(column) is None or (datetime.fromisoformat(actual) < datetime.fromisoformat(value)) != (op == "lt"):
                    return False
            else:
                raise AssertionError(f"FakeSupabase: unsupported filter {column}={condition}")
        return True

    @staticmethod
    def _column(row, wanted):
        """(name, value) of `column` or `name:column->key->key`, a part of a JSON column."""
        name, _, path = wanted.rpartition(":")
        column, *keys = path.split("->")
        value = row.get(column)
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return name or path, value

    # The functions of api/migrations/006_case_editor.sql (create_case_draft as in 008), which test_migrations.py runs for real.
    def _create_case_draft(self, a):
        t = self.tables
        case_id = a["p_case_id"]
        if not case_id:
            origin = next((v["case_id"] for v in t["case_versions"] if v["id"] == a["p_from"]), None)
            family = next((c["family_id"] for c in t["cases"] if c["id"] == origin), str(uuid.uuid4()))
            [case] = self._insert("cases", {"organization_id": a["p_organization_id"], "slug": a["p_slug"], "family_id": family,
                                            "sort_order": max([c["sort_order"] for c in t["cases"]], default=-1) + 1})
            case_id = case["id"]
        versions = [v for v in t["case_versions"] if v["case_id"] == case_id]
        if any(v["status"] == "draft" for v in versions):
            return None
        [draft] = self._insert("case_versions", {
            "case_id": case_id, "version": max([v["version"] for v in versions], default=0) + 1, "title": a["p_title"],
            "specialty": a["p_specialty"], "teaser": a["p_teaser"], "content": a["p_content"], "content_sha256": a["p_sha256"],
            "rubric": a["p_rubric"], "import_report": a["p_report"], "updated_by": a["p_admin"]})
        for asset in [x for x in t["case_assets"] if x["case_version_id"] == a["p_from"]]:
            self._insert("case_assets", {k: v for k, v in asset.items() if k not in ("id", "created_at")}
                         | {"case_version_id": draft["id"]})
        return draft["id"]

    def _publish_case_version(self, a):
        v = next(v for v in self.tables["case_versions"] if v["id"] == a["p_version"])
        draft = v["status"] == "draft"
        if v["status"] == "published" or v["revision"] != a["p_revision"] or draft and not (
                v["rubric"] and v["content_approved_at"] and v["rubric_approved_at"]):
            return None
        for other in self.tables["case_versions"]:
            if other["case_id"] == v["case_id"] and other["status"] == "published":
                other["status"] = "archived"
        v["status"] = "published"
        if draft:
            v.update(change_notes=a["p_notes"], published_by=a["p_admin"],
                     published_at=datetime.now(timezone.utc).isoformat())
        return v["id"]

    def _discard_case_draft(self, a):
        t, v = self.tables, next(v for v in self.tables["case_versions"] if v["id"] == a["p_version"])
        if v["status"] != "draft":
            return None
        t["case_assets"][:] = [x for x in t["case_assets"] if x["case_version_id"] != v["id"]]
        t["case_versions"].remove(v)
        if not any(x["case_id"] == v["case_id"] for x in t["case_versions"]):
            t["cases"][:] = [c for c in t["cases"] if c["id"] != v["case_id"]]
        return v["id"]

    # The function of api/migrations/007_grading.sql.
    def _revise_grade(self, a):
        attempt = next(x for x in self.tables["attempts"] if x["id"] == a["p_attempt"])
        done = [r for r in self.tables["grade_revisions"] if r["attempt_id"] == attempt["id"]]
        if attempt["status"] != "completed" or attempt["score"] is None or attempt["voided_at"] or a["p_number"] != len(done) + 1:
            return None
        self._insert("grade_revisions", {"attempt_id": attempt["id"], "number": a["p_number"], "admin_id": a["p_admin"],
                                         **{k: a[f"p_{k}"] for k in ("before", "after", "comments", "comment", "reason")}})
        attempt.update(score=a["p_after"]["total"], passed=a["p_after"]["passed"], published_at=None)
        return attempt["id"]

    # The functions and unique indexes of api/migrations/008_exams.sql.
    def _import_students(self, a):
        t, org, added = self.tables, a["p_organization"], 0
        for r in a["p_rows"]:
            account = next((s for s in t["students"] if s["login"] == r["login"]), None)
            if account and account["organization_id"] != org:
                return None
            if not account:
                [account] = self._insert("students", {"organization_id": org, "login": r["login"], "is_active": True})
                added += 1
            if r["group"]:
                self._insert("groups", {"organization_id": org, "name": r["group"]}, True)
                group = next(g for g in t["groups"] if (g["organization_id"], g["name"]) == (org, r["group"]))
                self._insert("group_members", {"group_id": group["id"], "student_id": account["id"]}, True)
        return added

    def _save_exam(self, a):
        t = self.tables
        if not a["p_id"]:
            [session] = self._insert("exam_sessions", {"organization_id": a["p_organization"], "created_by": a["p_admin"]})
        else:
            session = next(s for s in t["exam_sessions"] if s["id"] == a["p_id"])
            if session["revision"] != a["p_revision"] or session["status"] == "cancelled":
                return None
            session["revision"] += 1
        session.update(a["p_values"])
        pinned = ("case_version_id", "difficulty", "difficulty_version")
        old = [c for c in t["exam_cases"] if c["session_id"] == session["id"]]
        if [{k: c[k] for k in pinned} for c in old] != a["p_cases"]:
            t["exam_cases"][:] = [c for c in t["exam_cases"] if c not in old]
            for position, c in enumerate(a["p_cases"], 1):
                case_id = next(v["case_id"] for v in t["case_versions"] if v["id"] == c["case_version_id"])
                self._insert("exam_cases", {**c, "session_id": session["id"], "position": position, "case_id": case_id})
        t["exam_participants"][:] = [p for p in t["exam_participants"]
                                     if p["session_id"] != session["id"] or p["student_id"] in a["p_students"]]
        self._insert("exam_participants", [{"session_id": session["id"], "student_id": s} for s in a["p_students"]], True)
        return session["id"]

    def _breaks_exam_rules(self, new):
        same_run = [x for x in self.tables["attempts"] if x["exam_run_id"] and x["exam_run_id"] == new["exam_run_id"]]
        return any(x["status"] == "in_progress" or (x["exam_case_id"] == new["exam_case_id"] and not x["voided_at"]) for x in same_run)

    def _insert(self, table, rows, ignore_duplicates=False):
        """The rows added, or None if one of them breaks a unique constraint."""
        added = []
        for new in rows if isinstance(rows, list) else [rows]:
            now = datetime.now(timezone.utc).isoformat()
            row_id = next(self._ids) if table in ("attempt_orders", "audit_log", "system_settings") else str(uuid.uuid4())
            row = {"id": row_id, "created_at": now, **copy.deepcopy(self.DEFAULTS.get(table, {})), **new}
            if table == "cases":
                row.setdefault("family_id", str(uuid.uuid4()))
            if table == "exam_runs":
                row["started_at"] = now
            if any(all(row.get(c) is not None and row.get(c) == old.get(c) for c in columns)
                   for columns in self.UNIQUE[table] for old in self.tables[table] + added):
                if ignore_duplicates:
                    continue
                return None
            if table == "attempts" and self._breaks_exam_rules(row):
                return None
            added.append(row)
        self.tables[table].extend(added)
        return added

    def handle(self, method, path, headers, raw):
        parts = urlsplit(path)
        if function := re.fullmatch(r"/rest/v1/rpc/(\w+)", parts.path):
            answer = getattr(self, f"_{function.group(1)}")(json.loads(raw))
            return (200, answer) if answer is not None else (409, {"message": "refused"})
        table = re.fullmatch(r"/rest/v1/(\w+)", parts.path).group(1)
        headers = {k.lower(): v for k, v in headers.items()}
        self.schemas_used.add(headers.get("accept-profile"))
        self.schemas_used.add(headers.get("content-profile"))
        params = parse_qsl(parts.query)
        special = {k: v for k, v in params if k in ("select", "order", "limit", "offset", "on_conflict")}
        filters = [(k, v) for k, v in params if k not in special]
        rows = self.tables[table]

        if method == "POST":
            if table in self.fail_inserts_into:
                return 500, {"message": "insert failed"}
            added = self._insert(table, json.loads(raw), "resolution=ignore-duplicates" in headers["prefer"])
            if added is None:
                return 409, {"message": "duplicate key"}
            return 201, added

        found = [r for r in rows if self._matches(r, filters)]
        if method == "PATCH":
            if table in self.fail_updates_of:
                return 500, {"message": "update failed"}
            for row in found:
                queued = table == "attempts" and row["status"] == "in_progress"
                row.update(json.loads(raw))
                if queued and row["status"] == "submitted" and not row["voided_at"]:  # the trigger of 007_grading.sql
                    self._insert("grading_jobs", {"attempt_id": row["id"], "due_at": datetime.now(timezone.utc).isoformat()},
                                 ignore_duplicates=True)
            return 200, found
        if method == "DELETE":
            self.tables[table][:] = [r for r in rows if not any(r is f for f in found)]
            return 200, found
        if method == "GET":
            if "order" in special:
                for part in reversed(special["order"].split(",")):
                    column, _, direction = part.partition(".")
                    found.sort(key=lambda r: (isinstance(r.get(column), int) and r[column], str(r.get(column))), reverse=direction == "desc")
            found = found[int(special.get("offset", 0)):]
            if "limit" in special:
                found = found[: int(special["limit"])]
            columns = special.get("select", "*")
            if columns != "*":
                found = [dict(self._column(r, c) for c in columns.split(",")) for r in found]
            return 200, found
        raise AssertionError(f"FakeSupabase: unsupported method {method}")
