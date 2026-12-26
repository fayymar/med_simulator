# Patient Simulator — English version (branch `en`)

An English-only clinical case simulator. Students sign in with a personal access
token (no personal data). They split 25 minutes across five stages,
take a history from an AI patient, order examinations and investigations, and
get an AI review of their work.

The Russian version lives on branch `main` and is not affected by this branch.

## How it is deployed

One Render web service runs from this branch and serves both the pages and the API
(same address, no CORS setup).

| Part | Where |
|---|---|
| Pages (`index.html`, `exam.html`, `admin.html`, `cases.html`, `system.html` and others) | served by the backend |
| Backend | `api/` (FastAPI) on Render |
| Cases and images | private database tables, imported from `cases/` and `images/` |
| Database | Supabase, schema `medsim_en` (same project as the Russian version) |
| AI | Groq, model `openai/gpt-oss-120b` (default), or Claude Haiku 5.5: see below |

Roles, API and data: `docs/architecture.md`. Moving an existing installation to this version: `docs/deploy-phase1.md`,
then `docs/deploy-phase2.md`, `docs/deploy-phase3.md`, `docs/deploy-phase4.md`, `docs/deploy-phase5.md`, `docs/deploy-phase6.md`, `docs/deploy-phase7.md` and `docs/deploy-system-pages.md`.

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
- Students sign in with an access token. An instructor issues it in `admin.html`, for one student or for everybody
  who has none; it is shown only once. Until the first token a student can use the ID and password issued earlier.
- The database stores only hashes of passwords and tokens.
- A super admin adds instructors and resets their passwords under "Administration"; every instructor can change their own password.
- More accounts: `python api/tools/generate_accounts.py --students 50 --start-student 101 --admins 0 --out <folder>`,
  then run the generated `accounts.sql` in the Supabase SQL editor.
- Lost token: the instructor opens the student and issues a new one; the old one stops working.
  Forgotten password (students without a token): **Reset password** there gives a temporary one.

## Exam rules

- Before starting, the student splits exactly 25 minutes between the five stages with sliders
  (at least 1 minute per stage). Time saved in one stage is added to the next. The server keeps the clock.
- Every stage ends with a written conclusion. Without it the student cannot go on; when the time runs out,
  what was written is saved and the next stage opens.
- Work is saved while the student types. After a reload or a lost connection the case goes on from the same place.
- Questions to the patient and written answers must be in English. Text in Cyrillic or other
  non-Latin scripts is rejected with a warning; the evaluator treats non-English answers as not given.
- The student chooses a level: Easy, Intermediate or Advanced. It changes only the hints and how demanding the review is.
- Examinations and investigations are found by search in one catalogue, the same in every case, or requested in own words.
- Every image that is opened needs a written description.
- Examinations and investigations missing from a case answer
  "The information you requested is not available."

## Cases

Staff write and change cases on the site: `admin.html` → **Cases**. A case can be typed in, copied, or made from a Word
file (template: **Word template** there). It opens to students after its content and its rubric are approved and it is
published. A published version never changes; the next change is a new version.

The first five cases come from files:

`cases/index.json` lists the cases; each case is `cases/<id>.json` with an `en` section:
`patient`, `persona`, `greeting`, `history`, `exam`, `labs` (rows and images), optional
`stages` (`materials`, `question`), `correct_diagnosis`, `key_points`.
Images go to `images/cases/<id>/`. Exam and lab keys must match `api/catalogue.json`.
The site does not read these files: `python -m api.tools.import_cases` copies them to the database.

Current cases (SIMBA Adrenal 2027): adrenal incidentaloma, MACS, phaeochromocytoma,
adrenocortical carcinoma, primary aldosteronism.

## Local run

```bash
pip install -r api/requirements.txt
COOKIE_SECURE=0 SUPABASE_URL=... SUPABASE_SERVICE_KEY=... SUPABASE_SCHEMA=medsim_en GROQ_API_KEY=... uvicorn api.main:app --port 8000
```

Open http://127.0.0.1:8000/.

## Tests

`python -m pytest` — see `tests/README.md`.

## Licences

The MACS MRI images are from Radiopaedia.org (CC BY-NC-SA).
