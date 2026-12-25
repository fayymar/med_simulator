"""Shared HTTP helpers: request bodies, identifiers, rate limits."""
import json
import time
from collections import defaultdict, deque
from uuid import UUID

from fastapi import HTTPException, Request
from slowapi import Limiter
from slowapi.util import get_remote_address

MAX_BODY_BYTES = 256 * 1024


def client_ip(request: Request) -> str:
    # Render sits behind a proxy: without this every visitor would share one
    # address and one rate-limit bucket. A caller may forge the header, so what
    # matters is also limited per account or per attempt (see Throttle).
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or get_remote_address(request)


# Limits are per address. A whole class may sit behind one university address,
# so they are generous.
limiter = Limiter(key_func=client_ip)


class Throttle:
    """At most `limit` events per `seconds` for one key, counted in this process."""

    def __init__(self, limit: int, seconds: int):
        self.limit, self.seconds = limit, seconds
        self._events = defaultdict(deque)

    def check(self, key: str):
        now = time.monotonic()
        if len(self._events) > 10_000:  # forget keys that have been quiet
            for k in [k for k, e in self._events.items() if not e or e[-1] <= now - self.seconds]:
                del self._events[k]
        events = self._events[key]
        while events and events[0] <= now - self.seconds:
            events.popleft()
        if len(events) >= self.limit:
            raise HTTPException(429, "Too many requests. Please wait a few minutes and try again.")
        events.append(now)


async def read_json(request: Request) -> dict:
    """The request body as an object. Refuses other types and oversized bodies."""
    # A form on another site cannot send this type without a CORS preflight.
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected application/json")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "The request is too large")
    try:
        data = json.loads(body)
    except ValueError:  # includes invalid UTF-8
        raise HTTPException(400, "Invalid request")
    if not isinstance(data, dict):
        raise HTTPException(400, "Invalid request")
    return data


def as_uuid(value, name: str) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise HTTPException(400, f"Invalid {name}")


def as_text(value, name: str, max_chars: int) -> str:
    """A string the database can store, unchanged."""
    if value is None:
        return ""
    if not isinstance(value, str) or "\x00" in value:
        raise HTTPException(400, f"Invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(400, f"Invalid {name}")
    if len(value) > max_chars:
        raise HTTPException(400, f"The text is too long: at most {max_chars} characters")
    return value
