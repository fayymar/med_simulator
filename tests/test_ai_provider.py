"""The AI_PROVIDER switch: Groq (default) or Claude Haiku. Local stand-ins, no internet."""
import asyncio
import importlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from api import ai as ai_module, config

DIALOGUE = [
    {"role": "system", "content": "You are a patient."},
    {"role": "assistant", "content": "Good morning, doctor."},
    {"role": "user", "content": "What brings you here?"},
]


@pytest.fixture
def ai():
    """Answers both APIs; ai.status / ai.text / ai.stop_reason script the reply."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.requests.append((self.path, dict(self.headers), body))
            if server.status != 200:
                payload = {"type": "error", "error": {"type": "api_error", "message": "x"}}
            elif self.path == "/v1/messages":
                payload = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                           "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                                       {"type": "text", "text": server.text}],
                           "stop_reason": server.stop_reason, "stop_sequence": None,
                           "usage": {"input_tokens": 1, "output_tokens": 1}}
            else:
                payload = {"choices": [{"message": {"role": "assistant", "content": server.text}}]}
            data = json.dumps(payload).encode()
            self.send_response(server.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("retry-after-ms", "1")
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.status, server.text, server.stop_reason = [], 200, "My head hurts.", "end_turn"
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def load(ai, monkeypatch):
    def load(**env):
        for name in ("AI_PROVIDER", "PATIENT_AI", "EVALUATOR_AI", "CHAT_MODEL", "GROQ_MODEL", "HAIKU_MODEL"):
            monkeypatch.delenv(name, raising=False)
        settings = {"GROQ_API_KEY": "groq-test", "ANTHROPIC_API_KEY": "claude-test", "NO_PROXY": "127.0.0.1",
                    "no_proxy": "127.0.0.1", "GROQ_URL": f"{ai.url}/groq", "ANTHROPIC_BASE_URL": ai.url, **env}
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        # Reloaded in place, so api.ai sees the new values; its HTTP client belongs to one event loop.
        importlib.reload(config)
        return importlib.reload(ai_module)
    yield load
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(ai_module)


def run(coroutine):
    # In its own thread: Playwright keeps an event loop running in the main one.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


REVIEW = [{"role": "system", "content": "Review the work."}, {"role": "user", "content": "CASE DATA"}]
REVIEW_TEXT = '{"positive_points": ["a"], "negative_points": []}'


def test_groq_is_the_default_and_its_request_is_unchanged(ai, load):
    assert run(load().patient_reply(DIALOGUE)) == "My head hurts."
    path, _, body = ai.requests[0]
    assert path == "/groq"
    assert body == {"model": "openai/gpt-oss-120b", "messages": DIALOGUE, "temperature": 0.4,
                    "reasoning_effort": "low", "max_completion_tokens": 600}


def test_haiku_patient_gets_the_same_prompt_and_dialogue(ai, load):
    assert run(load(AI_PROVIDER="haiku").patient_reply(DIALOGUE)) == "My head hurts."
    path, _, body = ai.requests[0]
    assert path == "/v1/messages"
    assert body == {"model": "claude-haiku-5-5", "system": DIALOGUE[0]["content"],
                    "messages": [{"role": "user", "content": "Hello."}, *DIALOGUE[1:]],
                    "max_tokens": 2000, "output_config": {"effort": "low"}}


def test_haiku_evaluator_returns_a_review(ai, load):
    ai.text = REVIEW_TEXT
    module = load(AI_PROVIDER="haiku")
    assert run(module.review(REVIEW)) == {"positive_points": ["a"], "negative_points": []}
    body = ai.requests[0][2]
    assert body["system"] == "Review the work."
    assert body["messages"] == REVIEW[1:]
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": module.EVALUATION_SCHEMA}


def test_patient_and_evaluator_switch_separately(ai, load):
    ai.text = REVIEW_TEXT
    for env in ({"PATIENT_AI": "haiku"}, {"AI_PROVIDER": "haiku", "PATIENT_AI": "groq"}):
        run(load(**env).patient_reply(DIALOGUE))
        run(load(**env).review(REVIEW))
    assert [r[0] for r in ai.requests] == ["/v1/messages", "/groq", "/groq", "/v1/messages"]


def test_haiku_failures(ai, load):
    ai.status = 529
    assert run(load(AI_PROVIDER="haiku").patient_reply(DIALOGUE)) == ""  # as for Groq: the patient "did not catch that"
    assert len(ai.requests) == 2  # one retry
    module = load(AI_PROVIDER="haiku")
    with pytest.raises(module.ReviewFailed):
        run(module.review(REVIEW))
    ai.status, ai.stop_reason = 200, "refusal"
    assert run(load(AI_PROVIDER="haiku").patient_reply(DIALOGUE)) == ""


def test_missing_key_and_wrong_value(load):
    assert not load(AI_PROVIDER="haiku", ANTHROPIC_API_KEY="").patient_ready()
    assert load(PATIENT_AI="haiku", ANTHROPIC_API_KEY="").evaluator_ready()
    with pytest.raises(RuntimeError):
        load(AI_PROVIDER="claude")
