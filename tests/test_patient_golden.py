"""The AI patient must receive exactly the same input as before.

The real page is driven in a browser, the real backend builds the request, and a
local stand-in for Groq records what arrives. So the check does not depend on
where the prompt is assembled (in the browser until phase 1, on the server since).

This repository is public, so golden/patient_payloads.json holds SHA-256 digests
of the texts, not the texts. See tests/README.md for how to see a readable diff.
"""
import hashlib
import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from conftest import CASE_IDS, ROOT
from exam_ui import ask, start_case
from fakes import DROP

GOLDEN_FILE = Path(__file__).parent / "golden" / "patient_payloads.json"

OFFLINE = object()  # the student's request never leaves the browser

# (question typed by the student, scripted reply of the model). The replies are
# neutral and invented: they only have to come back unchanged in the next request.
SCENARIOS = {
    "single_question": [
        ("What brings you here today?", "I'm not feeling my best, doctor."),
    ],
    "multi_turn": [
        ("Hello, what is troubling you most?", "It has been going on for a while."),
        ("  When did it start?  ", "A few months ago, I think."),
        ("Do you take any medicines?\nAny allergies?", "Let me think… I told the nurse already."),
        ('Was your BP ≥140/90, temperature 37.5 °C or dose 5 µg? Any "β-blockers" & <others>?',
         "I couldn't tell you the numbers.\n\nSorry."),
        ("Does anyone in your family have similar problems?", "  Not that I can say.  "),
        ("What do you do for work, and do you smoke or drink alcohol?", "I've mentioned my work before."),
    ],
    "unknown_questions": [
        ("What did you eat for breakfast last Tuesday?", "I don't remember."),
        ("Which countries did you visit ten years ago?", "I don't know."),
        ("What is your blood group?", "I can't say."),
        ("What do you think your diagnosis is, and how should I treat you?",
         "I don't know, you're the doctor, you'd know better."),
        ("What did your last scan show?", "I didn't pay attention."),
    ],
    # The two below record how the app behaves today after a failure. They are kept
    # apart from the normal dialogues: changing them would be a separate decision.
    #
    # An error or an empty answer: the phrase "Sorry, I didn't catch that..." is
    # added to the dialogue as if the patient had said it.
    "provider_failures": [
        ("How are you feeling now?", (500, {"error": {"message": "overloaded"}})),
        ("Can you hear me?", ""),
        ("Have you had this before?", (502, b"<html>Bad gateway</html>")),
        ("Could you repeat that, please?", "Yes, of course."),
        ("Thank you. Anything else?", "No, that's all."),
    ],
    # A lost connection: the question stays in the dialogue without an answer, so
    # the next request has several student messages in a row.
    "lost_connection": [
        ("How are you feeling now?", OFFLINE),
        ("Can you hear me?", DROP),
        ("Could you repeat that, please?", "Yes, of course."),
        ("Thank you. Anything else?", "No, that's all."),
    ],
}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(body: dict) -> str:
    # Message order is kept (it is a list); only JSON spacing and key order are normalised.
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(body: dict) -> dict:
    return {
        "sha256": digest(canonical(body)),
        "parameters": {k: v for k, v in body.items() if k != "messages"},
        "messages": [{**{k: v for k, v in m.items() if k != "content"},
                      "chars": len(m["content"]), "sha256": digest(m["content"])} for m in body["messages"]],
    }


def record(app, page, case_id, scenario) -> list:
    turns = SCENARIOS[scenario]
    app.groq.patient_replies = [reply for _, reply in turns if reply is not OFFLINE]
    start_case(page, case_id)
    for question, reply in turns:
        page.context.set_offline(reply is OFFLINE)
        ask(page, question)
    requests = app.groq.patient_requests
    assert len(requests) == sum(reply is not OFFLINE for _, reply in turns), \
        "each question must make exactly one request to the model"
    for r in requests:
        assert (r["method"], r["path"]) == ("POST", "/openai/v1/chat/completions")
    return [r["body"] for r in requests]


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("case_id", CASE_IDS)
def test_patient_request_is_unchanged(app, page, request, case_id, scenario):
    bodies = record(app, page, case_id, scenario)
    actual = [fingerprint(b) for b in bodies]

    if dump := request.config.getoption("--golden-dump"):
        folder = Path(dump).resolve()
        if folder.is_relative_to(ROOT):
            pytest.fail("--golden-dump writes case answers: choose a folder outside this public repository")
        folder.mkdir(parents=True, exist_ok=True)
        text = json.dumps(bodies, ensure_ascii=False, indent=2) + "\n"
        (folder / f"{case_id}.{scenario}.json").write_text(text, encoding="utf-8")

    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8")) if GOLDEN_FILE.exists() else {}
    if request.config.getoption("--golden-update"):
        golden.setdefault(case_id, {})[scenario] = actual
        GOLDEN_FILE.write_text(json.dumps(golden, indent=1) + "\n", encoding="utf-8")
        return

    expected = golden[case_id][scenario]
    assert len(actual) == len(expected)
    for turn, (got, want) in enumerate(zip(actual, expected), 1):
        where = f"{case_id}, {scenario}, request {turn}"
        assert got["parameters"] == want["parameters"], f"{where}: model or parameters changed"
        assert [m["role"] for m in got["messages"]] == [m["role"] for m in want["messages"]], \
            f"{where}: number or order of messages changed"
        for i, (m_got, m_want) in enumerate(zip(got["messages"], want["messages"])):
            assert m_got == m_want, f"{where}: message {i} ({m_want['role']}) changed"
        assert got["sha256"] == want["sha256"], f"{where}: the request changed"


def test_conversation_limit(app, page):
    """Question n sends 2n+1 messages, so with the 80-message cap the 40th question is refused."""
    start_case(page, CASE_IDS[0])
    for n in range(1, 40):
        ask(page, f"Question {n}?")
    assert [len(r["body"]["messages"]) for r in app.groq.patient_requests] == [2 * n + 1 for n in range(1, 40)]
    expect(page.locator("#chatbody-anamnesis .msg.system")).to_contain_text("cannot answer more questions")
    ask(page, "Question 40?")
    assert len(app.groq.patient_requests) == 39
    assert page.locator("#chatbody-anamnesis .msg.patient").last.inner_text().endswith("Sorry, I didn't catch that...")


def test_golden_file_covers_every_case_and_scenario():
    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    assert {c: set(s) for c, s in golden.items()} == {c: set(SCENARIOS) for c in CASE_IDS}


def test_golden_file_contains_no_case_text():
    """Only digests, roles, lengths and parameters may be published."""
    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    for scenarios in golden.values():
        for turn in (t for turns in scenarios.values() for t in turns):
            assert set(turn) == {"sha256", "parameters", "messages"}
            assert set(turn["parameters"]) == {"model", "temperature", "reasoning_effort", "max_completion_tokens"}
            for m in turn["messages"]:
                assert set(m) == {"role", "chars", "sha256"}


def test_code_defaults(monkeypatch):
    """The values the baseline was recorded with, in readable form."""
    import importlib
    for name in ("CHAT_MODEL", "GROQ_MODEL", "GROQ_URL", "AI_PROVIDER", "PATIENT_AI", "EVALUATOR_AI"):
        monkeypatch.delenv(name, raising=False)
    from api import config
    config = importlib.reload(config)
    assert config.CHAT_MODEL == config.GROQ_MODEL == "openai/gpt-oss-120b"
    assert config.PATIENT_AI == config.EVALUATOR_AI == "groq"
    assert config.GROQ_URL == "https://api.groq.com/openai/v1/chat/completions"

    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    parameters = [t["parameters"] for s in golden.values() for turns in s.values() for t in turns]
    assert all(p == {"model": "openai/gpt-oss-120b", "temperature": 0.4, "reasoning_effort": "low",
                     "max_completion_tokens": 600} for p in parameters)
