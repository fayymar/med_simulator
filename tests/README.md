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
| `test_access.py` | Who can see and do what: every address without sign-in, as another student, from another organisation |
| `test_attempts.py` | An attempt from start to review, including lost connections, failures and attempts begun before phase 2 |
| `test_attempt_clock.py` | The server clock, stages, required answers, autosave, pause, annulment |
| `test_e2e_attempt.py` | The same in a browser: reload, offline, two tabs, a phone |
| `test_orders_and_levels.py` | The catalogue, requests in own words, image descriptions, difficulty levels |
| `test_e2e_workspace.py` | The case screen in a browser: search, images, reading finished stages, screen sizes |
| `test_editor.py` | The case editor: versions, approval, checks before publishing, rubric, images, who may do what |
| `test_word_import.py` | Word files: dangerous ones are refused, and only what the document says gets into the draft |
| `test_e2e_editor.py` | The case editor in a browser |
| `test_scoring.py` | Scores by a rubric: arithmetic, what needs no AI, which answers of the AI are refused |
| `test_grading.py` | The queue: failures, restarts, retries; corrections by instructors; results of exams |
| `test_e2e_grading.py` | Scores and corrections in a browser |
| `test_roster.py` | Anonymous IDs, groups, CSV files, who may practise which case |
| `test_exams.py` | Exams: window, order, attempts allowed, exceptions, warnings, publication, other organisations |
| `test_e2e_exams.py` | Groups, exams and access to practice in a browser |
| `test_analytics.py` | Figures against attempts worked out by hand, filters, CSV and Excel files, other organisations |
| `test_e2e_analytics.py` | The analytics page in a browser |
| `test_system.py` | Instructors, organisations, settings and the log of actions; own passwords of the staff |
| `test_e2e_system.py` | The same in a browser |
| `test_api_baseline.py` | Pages and sign-in with a password |
| `test_ai_provider.py` | The switch between Groq and Claude Haiku |
| `test_migrations.py` | The SQL files on a temporary PostgreSQL; skipped if it is not installed |
| `test_e2e_baseline.py` | Student and instructor journeys in a browser |

Nobody waits 25 minutes: `pass_time` moves the start of the clock back in the fake database.

A class of 50 at once on a test copy of the site: `load/README.md`. It is not part of `pytest`.

The files do not depend on each other, so they can run in parallel, one `pytest` per file.

## AI patient golden data

The AI patient must not change. For each of the five cases the tests play the
dialogues in `SCENARIOS` through the page and compare every request that reaches
Groq: model, parameters, system prompt, and the order and text of all messages.
The request is caught at the Groq end, so the data recorded when the browser built the
prompt stayed valid when phase 1 moved that to the server.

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
