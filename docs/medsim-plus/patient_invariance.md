# AI patient invariance

The AI patient must not change (master prompt §2). Phase 0 captures what it receives today, so that moving the prompt
assembly to the server (Phase 1) can be proven equivalent.

## What is pinned

For each of the 5 cases, 4 turns are driven through the real UI and backend against the fake stack, and the body the
backend sends to Groq is recorded:

1. "What brings you in today?"
2. "Do you smoke?"
3. "What did you have for breakfast this morning?" — a question outside the case data (expected answer "I don't know")
4. "Do you have any allergies to medicines?"

Fake Groq answers deterministically, so later turns carry a reproducible history. 20 payloads in total.

Committed: `tests/golden/patient_payload_digests.json` — per payload the model, parameters, role order and SHA-256 of
the system prompt, of the ordered messages and of the whole body. Full payloads contain hidden patient facts and are
written only to `tests/golden/private/` (git-ignored), because the repository is public.

## Baseline payload at HEAD `5e68634`

| Field | Value |
|---|---|
| model | `openai/gpt-oss-120b` (Groq) |
| temperature | 0.4 |
| reasoning_effort | `low` (added in `5e68634`) |
| max_completion_tokens | 600 (added in `5e68634`) |
| messages | `system` (prompt from `buildSystemPrompt()`), then `assistant` greeting, then alternating `user`/`assistant` |

At the audited commit `ede2ecb` the browser sent only `model` and `temperature: 0.4`; Groq then used its default
reasoning effort and no output cap. Which of the two is the protected baseline is decision **D-02** (open, owner).

## How to check

```bash
NODE_PATH=$(npm root -g) python -m pytest tests/golden -q
```

Regenerate digests only for an approved change: `UPDATE_GOLDEN=1 …`. A digest change in any PR that is not explicitly
approved is a release blocker.

Live responses are stochastic and are not compared byte for byte; a separate authorised staging smoke test will check
behaviour (Phase 8).
