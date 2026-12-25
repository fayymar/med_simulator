# Access, API and data

Status after phase 1 (security and data). Later phases are marked.

## Roles

| | Student | Instructor | Super admin |
|---|---|---|---|
| Cases | teaser; in an own attempt, what it has opened | – (editor: phase 4) | – (phase 4) |
| Attempts | own | own organisation, finished ones | all |
| Students, tokens, password reset | – | own organisation | all |
| Feedback | send | own organisation | all, including anonymous |

The server finds the user by the session cookie. IDs, roles and organisations sent by a browser are ignored.
Something outside the user's scope answers 404, as if it did not exist. Nobody becomes a super admin through
the site: see `deploy-phase1.md`. Creating organisations and staff still needs SQL.

## Sign-in

- **Access token**: 20 random characters (about 99 bits), shown once when issued. The database keeps its SHA-256
  digest. Valid for 180 days (`STUDENT_TOKEN_DAYS`). A new token, or revoking it, ends the student's sessions.
- **ID and password** (previous way): works for a student until their first token is issued, then never again.
  So the changeover happens student by student and needs no switch.
- **Staff**: ID and password.
- **Session**: a random value in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie; its digest is in `sessions`.
  12 hours (`STUDENT_SESSION_HOURS`, `STAFF_SESSION_HOURS`).
- Issuing and revoking tokens and resetting passwords are written to `audit_log`, which the database does not let
  anybody change.

## API

Errors are `{"detail": "text for the user"}`: 400 invalid, 401 not signed in, 404 not found or not yours,
409 wrong state, 413 too large, 429 too often, 502 AI failed, 503 database failed.

| Address | Purpose |
|---|---|
| `POST /api/login` | `{token}` or `{login, password}` |
| `POST /api/change-password`, `POST /api/logout`, `GET /api/me` | |
| `GET /api/cases`, `GET /api/cases/{id}` | Teasers; patient's age and gender before the start |
| `POST /api/attempts` | `{case_id}`: starts an attempt, returns the greeting, stage tasks and the common catalogue |
| `POST /api/attempts/{id}/chat` | `{questions: [{id, text}]}`: questions not answered yet; returns the turns from the first of them |
| `POST /api/attempts/{id}/orders` | `{stage, keys}`: results of examinations or investigations |
| `GET /api/attempts/{id}/assets/{id}` | An image, once its investigation has been ordered |
| `POST /api/attempts/{id}/finish` | Saves the answers |
| `POST /api/attempts/{id}/review` | AI review of saved work; repeat it if it failed |
| `GET /api/attempts`, `GET /api/attempts/{id}` | Own results |
| `POST /api/feedback` | |
| `POST /api/admin/login`, `/logout`, `GET /api/admin/me` | |
| `GET /api/admin/students`, `/students/{id}/attempts`, `/attempts/{id}`, `/attempts/{id}/assets/{id}` | |
| `POST /api/admin/student-tokens` | `{student_ids}` (up to 100): issues tokens, the only time they are shown |
| `POST /api/admin/students/{id}/revoke-token`, `/reset-password` | |
| `GET /api/admin/feedback`, `PUT /api/admin/feedback/{id}/status` | |

## An attempt

```
in_progress ──finish──▶ submitted ──review──▶ completed
                            └── AI failed: stays here, review can be repeated
```

The server keeps the dialogue (`attempt_messages`), the orders (`attempt_orders`) and the case version, and builds
the inputs of both models itself. **The patient's input is byte for byte what it was**, checked by
`tests/test_patient_golden.py`.

The timer, the order of stages and required answers are still checked only in the browser: phase 2.

## Case versions

`cases` (neutral ID for students, staff-only `slug`) → `case_versions` → `case_assets`. A draft can be edited; a
published version and its images cannot be changed or deleted, only archived. One version of a case is published at a
time. An attempt keeps the version it started with. `content` is `JSON`, not `JSONB`, because `JSONB` reorders keys.

## Contracts for later phases

Tables are added by the phase that uses them. Agreed shape, so that content can be prepared now:

- **Rubric** (phases 3–4), one per case version, the same at every difficulty: `tasks`, `weights`, `criteria`,
  `passing_threshold` (empty until faculty sets it), `status`, `approved_by`, `approved_at`. A version can be published
  only with its rubric approved.
  - Task: `{id, stage, type, label, required, order, image?}`; `type` is `answer`, `summary` or `image_description`.
  - Weights: `{stage: percent}`, total 100. Criterion: `{id, stage, task_id?, expected, alternatives[], max_points,
    partial_credit?, applies_when?, critical, image?, evidence}`.
  - `image` is the image's `source_path`; IDs never change once used.
- **Difficulty rules** (phases 3–4), one shared, versioned set for all cases. A level (`easy`, `intermediate`,
  `advanced`) changes only the hints and how demanding the grading is: `{hints: {stage: text}, required_depth,
  partial_credit_policy}`. It never changes the AI patient, the tasks or the criteria. Hints are the same for every
  case, so they cannot give away an answer.
- **Attempt** (phase 2): mode, difficulty level and version of the rules, time allocation, stage states with server deadlines, answers
  with revisions. Pinned at the start.
- **Grading queue** (phase 5): one job per submitted attempt with state, number of tries and time of the next one;
  the AI evaluation is never overwritten, instructor corrections are separate rows.
- **Groups and exam sessions** (phase 6): groups and members by anonymous ID; exam with window, cases, order, limit.
