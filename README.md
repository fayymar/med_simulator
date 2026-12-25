# Patient Simulator — English version (branch `en`)

An English-only clinical case simulator. Students sign in with an issued ID and
password (no personal data). They allocate up to 25 minutes across five stages,
take a history from an AI patient, order examinations and investigations, and
get an AI review of their work.

The Russian version lives on branch `main` and is not affected by this branch.

## How it is deployed

One Render web service runs from this branch and serves both the pages and the API
(same address, no CORS setup).

| Part | Where |
|---|---|
| Pages (`index.html`, `exam.html`, `admin.html`, `cases/`, `images/`) | served by the backend |
| Backend | `api/main.py` (FastAPI) on Render |
| Database | Supabase, schema `medsim_en` (same project as the Russian version) |
| AI | Groq, model `openai/gpt-oss-120b` (default), or Claude Haiku 5.5: see below |

### Render service settings

- Branch: `en`
- Root Directory: *(empty — the repository root)*
- Build Command: `pip install -r api/requirements.txt`
- Start Command: `uvicorn api.main:app --host 0.0.0.0 --port $PORT`
- Environment variables:
  - `GROQ_API_KEY`
  - `SUPABASE_URL` — `https://vcfcmzqcoqoonkrdqdon.supabase.co`
  - `SUPABASE_SERVICE_KEY` — the `sb_secret_...` key
  - `SUPABASE_SCHEMA` — `medsim_en`

In Supabase → Project Settings → Data API → Exposed schemas, add `medsim_en`.

Keep-alive: add an UptimeRobot HTTP monitor on `https://<service>.onrender.com/api/db-ping`
every 5 minutes. It keeps Render awake and touches the database so Supabase does not pause.

### Switching the AI: Groq or Claude Haiku

In Render → the service → Environment, set `AI_PROVIDER` and save (the service restarts):

- `AI_PROVIDER=groq` or not set: Groq, as before.
- `AI_PROVIDER=haiku`: Claude Haiku 5.5 for both the patient and the review. Needs `ANTHROPIC_API_KEY`.

To switch only one part, set `PATIENT_AI` or `EVALUATOR_AI` to `groq` or `haiku`; each overrides `AI_PROVIDER`.
Any other value stops the start. Prompts are the same for both. Haiku's API needs the dialogue to start with
the user, so a "Hello." goes before the patient's greeting; it does not accept `temperature`.

## Accounts

- Students: `STU-001` … `STU-100`; instructors: `ADM-01` … `ADM-10`.
- The database stores only password hashes. Passwords were handed out as a CSV outside the repository.
- More accounts: `python api/tools/generate_accounts.py --students 50 --start-student 101 --admins 0 --out <folder>`,
  then run the generated `accounts.sql` in the Supabase SQL editor.
- Forgotten password: an instructor opens the student in `admin.html` and presses **Reset password**.
  The student signs in with the temporary password and sets a new one.

## Exam rules

- Before starting, the student splits up to 25 minutes between the five stages with sliders
  (at least 1 minute per stage). Unallocated time is not used.
- Questions to the patient and written answers must be in English. Text in Cyrillic or other
  non-Latin scripts is rejected with a warning; the evaluator treats non-English answers as not given.
- Examinations and investigations missing from a case answer
  "The information you requested is not available."

## Cases

`cases/index.json` lists the cases; each case is `cases/<id>.json` with an `en` section:
`patient`, `persona`, `greeting`, `history`, `exam`, `labs` (rows and images), optional
`stages` (`materials`, `question`), `correct_diagnosis`, `key_points`.
Images go to `images/cases/<id>/`. Exam and lab keys must match the catalogue in `exam.html`.

Current cases (SIMBA Adrenal 2027): adrenal incidentaloma, MACS, phaeochromocytoma,
adrenocortical carcinoma, primary aldosteronism.

## Local run

```bash
pip install -r api/requirements.txt
SUPABASE_URL=... SUPABASE_SERVICE_KEY=... SUPABASE_SCHEMA=medsim_en GROQ_API_KEY=... uvicorn api.main:app --port 8000
```

Open http://127.0.0.1:8000/.

## Tests

`python -m pytest` — see `tests/README.md`.

## Licences

The MACS MRI images are from Radiopaedia.org (CC BY-NC-SA).
