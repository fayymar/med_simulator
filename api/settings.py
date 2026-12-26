"""Settings a super admin can change on the site. Until then the values of config.py apply."""
import logging

from . import config, db

log = logging.getLogger("uvicorn.error")

# {name: (default, lowest, highest)}; whole numbers.
LIMITS = {
    "student_token_days": (config.STUDENT_TOKEN_DAYS, 1, 400),
    "student_session_hours": (config.STUDENT_SESSION_HOURS, 2, 72),
    "staff_session_hours": (config.STAFF_SESSION_HOURS, 1, 72),
}
DEFAULTS = {name: default for name, (default, _, _) in LIMITS.items()}


async def current() -> dict:
    row = await db.select_one("system_settings", "settings", order="id.desc")
    return {**DEFAULTS, **{k: v for k, v in (row["settings"] if row else {}).items() if k in LIMITS}}


async def value(name: str) -> int:
    """For sign-in and tokens, which must not stop because the settings cannot be read."""
    try:
        return (await current())[name]
    except db.DatabaseError as e:
        log.error("Settings: %s; the default is used", e)
        return DEFAULTS[name]
