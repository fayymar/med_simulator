"""Access to Supabase tables through its REST interface (PostgREST)."""
import httpx

from . import config


class DatabaseError(Exception):
    """The database refused a request or could not be reached."""

    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.conflict = conflict


PAGE = 1000
KEYS = {"group_members": "group_id,student_id", "exam_participants": "session_id,student_id", "grading_jobs": "attempt_id",
        "grade_revisions": "attempt_id,number"}

client = httpx.AsyncClient(timeout=10)


def _headers(prefer: str) -> dict:
    headers = {
        "apikey": config.SUPABASE_KEY or "",
        "Content-Type": "application/json",
        "Prefer": prefer,
        "Accept-Profile": config.SUPABASE_SCHEMA,
        "Content-Profile": config.SUPABASE_SCHEMA,
    }
    # New Supabase secret keys (sb_secret_...) go only in apikey;
    # the legacy service_role JWT also needs Authorization.
    if config.SUPABASE_KEY and not config.SUPABASE_KEY.startswith("sb_"):
        headers["Authorization"] = f"Bearer {config.SUPABASE_KEY}"
    return headers


async def _call(method: str, table: str, params: dict, body=None, prefer: str = "return=representation"):
    try:
        resp = await client.request(method, f"{config.SUPABASE_URL}/rest/v1/{table}", params=params,
                                    json=body, headers=_headers(prefer))
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise DatabaseError(f"{method} {table}: {type(e).__name__}") from e
    if resp.status_code >= 300:
        # The answer may quote stored values, so only its status is reported.
        raise DatabaseError(f"{method} {table}: HTTP {resp.status_code}", conflict=resp.status_code == 409)
    return resp.json() if resp.content else []


def eq(value) -> str:
    return f"eq.{value}"


def is_in(values) -> str:
    """Only for values that need no quoting, such as UUIDs."""
    return f"in.({','.join(values)})"


async def select(table: str, columns: str = "*", **filters) -> list:
    """Filters are PostgREST conditions, a list for several on one column; `order` and `limit` are passed the same way."""
    return await _call("GET", table, {"select": columns, **filters})


async def select_one(table: str, columns: str = "*", **filters):
    rows = await select(table, columns, limit="1", **filters)
    return rows[0] if rows else None


async def pages(table: str, columns: str = "*", size: int = PAGE, **filters):
    """Every row, however many, in lists of `size`: one answer of the Data API holds at most 1000."""
    start = 0
    while True:
        page = await select(table, columns, **{"order": KEYS.get(table, "id"), **filters}, limit=str(size), offset=str(start))
        yield page
        if len(page) < size:
            return
        start += size


async def select_all(table: str, columns: str = "*", **filters) -> list:
    return [row async for page in pages(table, columns, **filters) for row in page]


async def select_in(table: str, column: str, values, columns: str = "*", **filters) -> list:
    """The rows whose `column` is one of these UUIDs, asked for in parts that keep the address short."""
    values, rows = sorted(values), []
    for i in range(0, len(values), 100):
        rows += await select_all(table, columns, **{column: is_in(values[i:i + 100]), **filters})
    return rows


async def insert(table: str, rows, ignore_duplicates_on: str = None) -> list:
    if ignore_duplicates_on:
        return await _call("POST", table, {"on_conflict": ignore_duplicates_on}, rows,
                           "return=representation,resolution=ignore-duplicates")
    return await _call("POST", table, {}, rows)


async def delete(table: str, **filters) -> list:
    if not filters:
        raise ValueError("Refusing to empty a whole table")
    return await _call("DELETE", table, filters)


async def call(function: str, **arguments):
    """A database function: several changes that happen together or not at all."""
    return await _call("POST", f"rpc/{function}", {}, arguments)


async def update(table: str, values: dict, **filters) -> list:
    if not filters:
        raise ValueError("Refusing to update a whole table")
    return await _call("PATCH", table, filters, values)
