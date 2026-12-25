"""Local stand-ins for Groq and Supabase. Nothing here talks to the internet."""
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
    body is a dict or raw bytes, or DROP, for provider failures.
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
        if isinstance(reply, tuple) or reply is DROP:
            return reply
        return 200, {"choices": [{"message": {"role": "assistant", "content": reply}}]}


class FakeSupabase(_Server):
    """The small part of PostgREST the backend uses: eq/in filters, order, select, insert, patch."""

    TABLES = ("organizations", "students", "admins", "attempts", "feedback")

    def __init__(self):
        self.reset()
        super().__init__()

    def reset(self):
        self.tables = {name: [] for name in self.TABLES}
        self.schemas_used = set()
        self.fail_inserts_into = set()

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
            else:
                raise AssertionError(f"FakeSupabase: unsupported filter {column}={condition}")
        return True

    def handle(self, method, path, headers, raw):
        parts = urlsplit(path)
        table = re.fullmatch(r"/rest/v1/(\w+)", parts.path).group(1)
        headers = {k.lower(): v for k, v in headers.items()}
        self.schemas_used.add(headers.get("accept-profile"))
        self.schemas_used.add(headers.get("content-profile"))
        params = parse_qsl(parts.query)
        special = {k: v for k, v in params if k in ("select", "order", "limit")}
        filters = [(k, v) for k, v in params if k not in special]
        rows = self.tables[table]

        if method == "POST":
            if table in self.fail_inserts_into:
                return 500, {"message": "insert failed"}
            now = datetime.now(timezone.utc).isoformat()
            defaults = {"id": str(uuid.uuid4()), "created_at": now}
            if table == "attempts":
                defaults["started_at"] = now
            if table == "feedback":
                defaults["status"] = "new"
            row = {**defaults, **json.loads(raw)}
            rows.append(row)
            return 201, [row]

        found = [r for r in rows if self._matches(r, filters)]
        if method == "PATCH":
            for row in found:
                row.update(json.loads(raw))
            return 200, found
        if method == "GET":
            if "order" in special:
                column, _, direction = special["order"].partition(".")
                found.sort(key=lambda r: str(r.get(column)), reverse=direction == "desc")
            if "limit" in special:
                found = found[: int(special["limit"])]
            columns = special.get("select", "*")
            if columns != "*":
                found = [{c: r.get(c) for c in columns.split(",")} for r in found]
            return 200, found
        raise AssertionError(f"FakeSupabase: unsupported method {method}")
