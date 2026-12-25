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
        "student_tokens": [("token_hash",)], "sessions": [("token_hash",)], "audit_log": [],
        "cases": [("slug",)], "case_versions": [("case_id", "version")],
        "case_assets": [("case_version_id", "source_path")],
        "attempt_messages": [("attempt_id", "seq"), ("attempt_id", "client_id")],
        "attempt_orders": [("attempt_id", "stage", "item_key")],
        "grading_jobs": [("attempt_id",)], "grade_revisions": [("attempt_id", "number")],
    }
    DEFAULTS = {
        "attempts": {"status": "completed", "case_version_id": None, "evaluation": None, "blocks": {}, "mode": "practice",
                     "allocation": None, "stage": None, "active_seconds": 0, "clock_started_at": None, "expires_at": None,
                     "stage_log": {}, "answers": {}, "page_id": None, "revision": 0, "finished_at": None,
                     "voided_at": None, "voided_by": None, "void_reason": None, "difficulty": None, "difficulty_version": None,
                     "score": None, "passed": None, "published_at": None},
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
            elif op == "lt":  # used for timestamps, all of them in UTC and in the same format
                if row.get(column) is None or not actual < value:
                    return False
            else:
                raise AssertionError(f"FakeSupabase: unsupported filter {column}={condition}")
        return True

    # The functions of api/migrations/006_case_editor.sql, which test_migrations.py runs for real.
    def _create_case_draft(self, a):
        t = self.tables
        case_id = a["p_case_id"]
        if not case_id:
            [case] = self._insert("cases", {"organization_id": a["p_organization_id"], "slug": a["p_slug"],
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

    def _insert(self, table, rows, ignore_duplicates=False):
        """The rows added, or None if one of them breaks a unique constraint."""
        added = []
        for new in rows if isinstance(rows, list) else [rows]:
            now = datetime.now(timezone.utc).isoformat()
            row_id = next(self._ids) if table in ("attempt_orders", "audit_log") else str(uuid.uuid4())
            row = {"id": row_id, "created_at": now, **copy.deepcopy(self.DEFAULTS.get(table, {})), **new}
            if any(all(row.get(c) is not None and row.get(c) == old.get(c) for c in columns)
                   for columns in self.UNIQUE[table] for old in self.tables[table] + added):
                if ignore_duplicates:
                    continue
                return None
            added.append(row)
        self.tables[table].extend(added)
        return added

    def handle(self, method, path, headers, raw):
        parts = urlsplit(path)
        if function := re.fullmatch(r"/rest/v1/rpc/(\w+)", parts.path):
            answer = getattr(self, f"_{function.group(1)}")(json.loads(raw))
            return (200, answer) if answer else (409, {"message": "refused"})
        table = re.fullmatch(r"/rest/v1/(\w+)", parts.path).group(1)
        headers = {k.lower(): v for k, v in headers.items()}
        self.schemas_used.add(headers.get("accept-profile"))
        self.schemas_used.add(headers.get("content-profile"))
        params = parse_qsl(parts.query)
        special = {k: v for k, v in params if k in ("select", "order", "limit", "on_conflict")}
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
                column, _, direction = special["order"].partition(".")
                found.sort(key=lambda r: (isinstance(r.get(column), int) and r[column], str(r.get(column))), reverse=direction == "desc")
            if "limit" in special:
                found = found[: int(special["limit"])]
            columns = special.get("select", "*")
            if columns != "*":
                found = [{c: r.get(c) for c in columns.split(",")} for r in found]
            return 200, found
        raise AssertionError(f"FakeSupabase: unsupported method {method}")
