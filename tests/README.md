# Tests

They run the real backend and the real pages. Groq and Supabase are replaced by
small local servers (`fakes.py`), so no keys, internet or production data are
used. Passing tests do not prove that the live Groq or Supabase integration works.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r tests/requirements.txt
playwright install chromium      # or set CHROMIUM_PATH to an installed Chromium
python -m pytest
```

| File | What it checks |
|---|---|
| `test_patient_golden.py` | The AI patient receives exactly the same request as before |
| `test_api_baseline.py` | Backend behaviour over HTTP |
| `test_e2e_baseline.py` | Student and instructor journeys in a browser |
| `test_known_gaps.py` | Known problems that still exist. A failure means the gap was closed: replace the test with one for the correct behaviour |

## AI patient golden data

The AI patient must not change. For each of the five cases the tests play the
dialogues in `SCENARIOS` through the page and compare every request that reaches
Groq: model, parameters, system prompt, and the order and text of all messages.
The request is caught at the Groq end, so the same data stays valid when the
prompt assembly moves to the server. Only `exam_ui.py` should need changes then.

`single_question`, `multi_turn` and `unknown_questions` are normal dialogues.
`provider_failures` and `lost_connection` record what the app does today after an error.

The baseline is recorded with the defaults in the code. If `CHAT_MODEL` or
`GROQ_MODEL` is set on the server, the real model may differ: check it there.

This repository is public, so `golden/patient_payloads.json` contains only
SHA-256 digests, lengths, roles and parameters. To see what changed, write the
readable requests to a folder **outside** the repository, before and after:

```bash
python -m pytest tests/test_patient_golden.py --golden-dump /private/folder
```

`--golden-update` rewrites the digests. Use it only when the owner has approved a
change to the patient or a case, never to make a failing test pass.
