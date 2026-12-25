"""The AI_PROVIDER switch: Groq (default) or Claude Haiku. Local stand-ins, no internet."""
import asyncio
import importlib
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
        from api import main
        return importlib.reload(main)
    yield load
    monkeypatch.undo()
    from api import main
    importlib.reload(main)


def chat(main):
    return TestClient(main.app).post("/api/chat", json={"messages": DIALOGUE})


def evaluate(main):
    messages = [{"role": "system", "content": main.EVALUATOR_SYSTEM}, {"role": "user", "content": "CASE DATA"}]
    # In its own thread: Playwright keeps an event loop running in the main one.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, main.request_evaluation(messages)).result()


def test_groq_is_the_default_and_its_request_is_unchanged(ai, load):
    assert chat(load()).json()["choices"][0]["message"]["content"] == "My head hurts."
    path, _, body = ai.requests[0]
    assert path == "/groq"
    assert body == {"model": "openai/gpt-oss-120b", "messages": DIALOGUE, "temperature": 0.4,
                    "reasoning_effort": "low", "max_completion_tokens": 600}


def test_haiku_patient_gets_the_same_prompt_and_dialogue(ai, load):
    response = chat(load(AI_PROVIDER="haiku"))
    assert response.json() == {"choices": [{"message": {"role": "assistant", "content": "My head hurts."}}]}
    path, headers, body = ai.requests[0]
    assert path == "/v1/messages"
    assert headers["Authorization"] == "Bearer claude-test"
    assert body == {"model": "claude-haiku-5-5", "system": DIALOGUE[0]["content"],
                    "messages": [{"role": "user", "content": "Hello."}, *DIALOGUE[1:]],
                    "max_tokens": 2000, "output_config": {"effort": "low"}}


def test_haiku_evaluator_returns_json(ai, load):
    ai.text = '{"positive_points": ["a"], "negative_points": []}'
    main = load(AI_PROVIDER="haiku")
    assert json.loads(evaluate(main)) == {"positive_points": ["a"], "negative_points": []}
    body = ai.requests[0][2]
    assert body["system"] == main.EVALUATOR_SYSTEM
    assert body["messages"] == [{"role": "user", "content": "CASE DATA"}]
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": main.EVALUATION_SCHEMA}


def test_patient_and_evaluator_switch_separately(ai, load):
    main = load(PATIENT_AI="haiku")
    chat(main)
    evaluate(main)
    main = load(AI_PROVIDER="haiku", PATIENT_AI="groq")
    chat(main)
    evaluate(main)
    assert [r[0] for r in ai.requests] == ["/v1/messages", "/groq", "/groq", "/v1/messages"]


def test_haiku_failures(ai, load):
    main = load(AI_PROVIDER="haiku")
    ai.status = 529
    assert chat(main).status_code == 529
    assert len(ai.requests) == 2  # one retry
    with pytest.raises(HTTPException) as error:
        evaluate(main)
    assert error.value.status_code == 502
    ai.status, ai.stop_reason = 200, "refusal"
    assert chat(main).json()["choices"][0]["message"]["content"] == ""


def test_missing_key_and_wrong_value(load):
    assert chat(load(AI_PROVIDER="haiku", ANTHROPIC_API_KEY="")).status_code == 500
    with pytest.raises(RuntimeError):
        load(AI_PROVIDER="claude")
