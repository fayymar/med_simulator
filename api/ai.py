"""Calls to the AI providers. The rest of the application does not know which one answers."""
import json

import anthropic
import httpx

from . import config

client = httpx.AsyncClient()


class ConnectionLost(Exception):
    """No answer arrived, so it is unknown whether the provider saw the request."""


class ReviewFailed(Exception):
    """The evaluator's model did not return a usable answer."""


def _key(provider: str):
    return config.ANTHROPIC_KEY if provider == "haiku" else config.GROQ_KEY


def patient_ready() -> bool:
    return bool(_key(config.PATIENT_AI))


def evaluator_ready(provider: str = None) -> bool:
    return bool(_key(provider or config.EVALUATOR_AI))


def evaluator_model(provider: str) -> str:
    return config.HAIKU_MODEL if provider == "haiku" else config.GROQ_MODEL


def other_evaluator() -> str:
    """The provider to fall back on when the chosen one keeps failing; the chosen one if the other has no key."""
    other = "groq" if config.EVALUATOR_AI == "haiku" else "haiku"
    return other if _key(other) else config.EVALUATOR_AI


async def _ask_groq(payload: dict, timeout: int) -> str:
    """The text of the answer; an empty string for an error or an unreadable answer."""
    try:
        response = await client.post(
            config.GROQ_URL, json=payload, timeout=timeout,
            headers={"Authorization": f"Bearer {config.GROQ_KEY}", "Content-Type": "application/json"})
    except httpx.TransportError as e:
        raise ConnectionLost from e
    if response.status_code != 200:
        return ""
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, LookupError, TypeError):
        return ""
    return content if isinstance(content, str) else ""


async def _ask_haiku(messages: list, *, effort: str, max_tokens: int, timeout: int, schema: dict = None) -> str:
    """Sends a system + dialogue list to Claude Haiku. Returns "" if there is no complete answer."""
    system, dialogue = messages[0]["content"], messages[1:]
    # The dialogue opens with the patient's greeting, but this API requires the
    # first turn to come from the user.
    if dialogue and dialogue[0]["role"] == "assistant":
        dialogue = [{"role": "user", "content": "Hello."}] + dialogue
    output_config = {"effort": effort}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    try:
        async with anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_KEY, timeout=timeout, max_retries=1) as claude:
            response = await claude.messages.create(
                model=config.HAIKU_MODEL,
                system=system,
                messages=dialogue,
                max_tokens=max_tokens,  # includes hidden reasoning
                output_config=output_config,
            )
    except anthropic.APIConnectionError as e:
        raise ConnectionLost from e
    except anthropic.APIError:
        return ""
    if response.stop_reason != "end_turn":  # refused or cut off
        return ""
    return "".join(block.text for block in response.content if block.type == "text")


async def patient_reply(messages: list) -> str:
    """The AI patient. The Groq request must not change: see tests/test_patient_golden.py."""
    if config.PATIENT_AI == "haiku":
        return await _ask_haiku(messages, effort="low", max_tokens=2000, timeout=30)
    return await _ask_groq({
        "model": config.CHAT_MODEL,
        "messages": messages,
        "temperature": 0.4,
        # A patient answers in 1–3 sentences: no need for long hidden reasoning.
        "reasoning_effort": "low",
        "max_completion_tokens": 600,
    }, timeout=30)


EVALUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "positive_points": {"type": "array", "items": {"type": "string"}},
        "negative_points": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["positive_points", "negative_points"],
    "additionalProperties": False,
}


async def structured(messages: list, schema: dict, *, max_tokens: int = 16000, timeout: int = 60,
                     provider: str = None) -> dict:
    """An answer from the evaluator's model as an object. Its fields are not checked here."""
    try:
        if (provider or config.EVALUATOR_AI) == "haiku":
            text = await _ask_haiku(messages, effort="medium", max_tokens=max_tokens, timeout=timeout, schema=schema)
        else:
            text = await _ask_groq({
                "model": config.GROQ_MODEL,
                "messages": messages,
                "response_format": {"type": "json_object"},
                "temperature": 0.3,
            }, timeout=timeout)
        data = json.loads(text)
    except ConnectionLost as e:
        raise ReviewFailed("No connection to the AI service") from e
    except ValueError as e:
        raise ReviewFailed("The AI gave no usable answer" if text else "The AI service refused or did not finish") from e
    if not isinstance(data, dict):
        raise ReviewFailed("The AI gave no usable answer")
    return data


async def review(messages: list, provider: str = None) -> dict:
    """The evaluator's review, checked to have the expected shape."""
    data = await structured(messages, EVALUATION_SCHEMA, provider=provider)
    points = {name: data.get(name) for name in ("positive_points", "negative_points")}
    if not all(isinstance(p, list) and all(isinstance(t, str) for t in p) for p in points.values()):
        raise ReviewFailed("The AI gave no usable answer")
    return points
