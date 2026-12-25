"""Digests of AI-patient payloads.

Full payloads contain hidden patient facts, so they stay out of the public
repository (tests/golden/private/, git-ignored). Only digests are committed:
a later phase proves invariance by rebuilding the payloads on the server and
comparing digests.
"""
import hashlib
import json


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha(obj) -> str:
    text = obj if isinstance(obj, str) else canonical(obj)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest(entry: dict) -> dict:
    body = entry["body"]
    msgs = body["messages"]
    return {
        "case_id": entry["case_id"],
        "turn": entry["turn"],
        "unknown_question": entry["unknown_question"],
        "model": body["model"],
        "params": {k: v for k, v in body.items() if k not in ("model", "messages")},
        "roles": [m["role"] for m in msgs],
        "system_prompt_sha256": sha(msgs[0]["content"]),
        "messages_sha256": sha(msgs),
        "payload_sha256": sha(body),
    }
