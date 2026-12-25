"""Settings. Secrets come only from environment variables."""
import os

GROQ_KEY = os.environ.get("GROQ_API_KEY")
GROQ_URL = os.environ.get("GROQ_URL", "https://api.groq.com/openai/v1/chat/completions")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
CHAT_MODEL = os.environ.get("CHAT_MODEL", GROQ_MODEL)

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

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")
SUPABASE_SCHEMA = os.environ.get("SUPABASE_SCHEMA", "medsim_en")

STUDENT_SESSION_HOURS = int(os.environ.get("STUDENT_SESSION_HOURS", "12"))
STAFF_SESSION_HOURS = int(os.environ.get("STAFF_SESSION_HOURS", "12"))
STUDENT_TOKEN_DAYS = int(os.environ.get("STUDENT_TOKEN_DAYS", "180"))
STARTS_PER_HOUR = int(os.environ.get("STARTS_PER_HOUR", "30"))  # attempts one student may begin
EXPIRY_CHECK_SECONDS = float(os.environ.get("EXPIRY_CHECK_SECONDS", "30"))  # how often abandoned attempts are submitted
# Set to 0 only for local work over plain http.
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") != "0"
