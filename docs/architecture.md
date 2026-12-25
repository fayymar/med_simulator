# Access, API and data

Status after phase 4 (case editor, versions, rubrics). Later phases are marked.

## Roles

| | Student | Instructor | Super admin |
|---|---|---|---|
| Cases | teaser; in an own attempt, what it has opened | own organisation; shared cases: view and copy | all, shared ones included |
| Attempts | own | own organisation; can annul | all |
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
| `GET /api/cases`, `GET /api/cases/{id}` | Teasers; patient's age and gender and the levels before the start |
| `POST /api/attempts` | `{case_id, minutes: {stage: n}, difficulty, page}`: starts an attempt, or goes on with the unfinished one. Returns the state: clock, tasks, answers, dialogue, results, the common catalogue |
| `POST /api/attempts/{id}/open` | `{page}`: the same state after a reload; from now on only this page may change it |
| `POST /api/attempts/{id}/answers` | `{page, stage, answers: {task: text}}`: autosave; without answers it returns only the clock |
| `POST /api/attempts/{id}/advance` | `{page, stage, answers}`: closes a stage; repeating it is safe |
| `POST /api/attempts/{id}/pause`, `/resume` | `{page}`: practice only |
| `POST /api/attempts/{id}/chat` | `{page, questions: [{id, text}]}`: questions not answered yet; returns the turns from the first of them |
| `POST /api/attempts/{id}/orders` | `{page, stage, keys}` or `{page, stage, text, as_written?}`: results of examinations or investigations, and the tasks of the stage |
| `GET /api/attempts/{id}/assets/{id}` | An image, once its investigation has been ordered |
| `POST /api/attempts/{id}/finish` | Only for attempts started before phase 2 |
| `POST /api/attempts/{id}/review` | AI review of saved work; repeat it if it failed |
| `GET /api/attempts`, `GET /api/attempts/{id}` | Own results |
| `POST /api/feedback` | |
| `POST /api/admin/login`, `/logout`, `GET /api/admin/me` | |
| `GET /api/admin/students`, `/students/{id}/attempts`, `/attempts/{id}`, `/attempts/{id}/assets/{id}` | |
| `GET /api/admin/cases`, `POST /api/admin/cases` | Cases with their versions; `{title}`: a new empty draft |
| `POST /api/admin/cases/import`, `GET /api/admin/case-template` | A .docx file as the body: a draft; the Word template |
| `GET /api/admin/case-editor` | Catalogue, stages, levels |
| `GET`, `PUT /api/admin/case-versions/{id}` | The whole version with its problems; the whole draft with its `revision` |
| `POST /api/admin/case-versions/{id}/draft`, `/copy`, `/discard` | Next version; a new separate case; delete a draft |
| `POST /api/admin/case-versions/{id}/approve`, `/publish`, `/archive`, `/restore` | `{revision, part}`, `{revision, notes}`, –, – |
| `GET /api/admin/case-versions/{id}/preview/{level}` | What a student would see; no attempt is made |
| `POST /api/admin/case-versions/{id}/assets`, `GET`, `DELETE .../assets/{id}` | Images; the body is the file |
| `POST /api/admin/case-versions/{id}/suggest-criteria` | AI suggestions for the rubric, not saved |
| `POST /api/admin/attempts/{id}/annul` | `{reason}` |
| `POST /api/admin/student-tokens` | `{student_ids}` (up to 100): issues tokens, the only time they are shown |
| `POST /api/admin/students/{id}/revoke-token`, `/reset-password` | |
| `GET /api/admin/feedback`, `PUT /api/admin/feedback/{id}/status` | |

## An attempt

```
in_progress ──last stage closed, or 25 minutes used──▶ submitted ──review──▶ completed
  anamnesis → exam → preliminary_diagnosis → labs → final    └── AI failed: stays here, review can be repeated
```

The rules are in `api/attempts.py`. The server keeps the clock, the stages, the answers, the dialogue
(`attempt_messages`), the orders (`attempt_orders`) and the case version, and builds the inputs of both models itself.
**The patient's input is byte for byte what it was**, checked by `tests/test_patient_golden.py`.

- **Clock.** The student splits exactly 25 minutes, at least 1 per stage (`allocation`). Time used is `active_seconds`
  plus the time since `clock_started_at`. Stage *k* ends when it reaches the sum of the first *k* allocations, so saved
  time moves on by itself. Nothing has to run for this: each request first closes the stages whose time is over.
- **Leaving a stage** needs every answer (`cases.tasks`), checked by the server; punctuation or spaces are not an answer.
  When the time runs out nothing is required: what was saved stays, and `stage_log` lists what is missing.
- **Grace.** The last answers may arrive up to 5 seconds late. The next stage still began on time.
- **Autosave.** The page saves 2 seconds after the student stops typing, at the latest every 8 seconds, and when it is
  hidden. Until the server confirms, the text is also in `localStorage`, and it is removed on sign-out.
- **One page at a time.** The page that opened the attempt last may change it (`page_id`); others get `elsewhere`.
  `revision` stops two server processes from overwriting each other, which matters during a release.
- **Pause** is for `practice`. Every attempt is `practice` until phase 6 adds exams.
- **Students who never return**: every 30 seconds (`EXPIRY_CHECK_SECONDS`) the server submits attempts whose 25 minutes
  are over. Their AI review is made when the student opens the attempt; a queue comes in phase 5.
- **Submitted work** cannot be changed, which the database enforces. An instructor can annul an attempt with a reason: it
  stays readable, does not count, and the student can start again.

A refused change answers with a `code` that tells the page what to do: `stage`, `finished`, `paused`, `changed` (load
the current state), `elsewhere`, `missing` (422, with the list), `no_pause`, `reload` (page older than the server), `old`
(attempt from before phase 2).

## Examinations and investigations

- **One catalogue** (`api/catalogue.json`): keys, names, synonyms, categories. It is the same in every case and at every
  level and says nothing about what a case has. Keys used by cases must not change. The page searches it: exact names
  first, then beginnings and parts of names, and misspelt words only when nothing else fits.
- **Requests in own words** are matched by the server (`api/catalogue.py`) only when the text is exactly the name or a
  synonym of one item. Otherwise the answer is `choices` (what it may mean) or `other_stage`, and nothing is ordered.
  With `as_written` the request is recorded under `own:<text>` and has no result. No AI takes part in this.
- **Results** come only from the case version. An item without data answers "The information you requested is not
  available." An order is recorded once, with its time; `requested_as` keeps the student's wording.
- **Images**: each opened image adds a required task `image_<asset ID>` to its stage. Images that were not opened add
  nothing. The reviewer model cannot see images: it gets the written report of the case instead.
  The student gets an image without its report, which would give away the description.

## Difficulty

`api/difficulty.json` holds the rules by version, one set for all cases: hints per stage, required depth, how partly
correct answers count. An attempt keeps its level and the version of the rules (`difficulty`, `difficulty_version`),
which the database does not let anybody change. **Do not edit a version that attempts have used: add the next one.**
The texts of version 1 are a proposal, not yet approved by faculty. The patient, results, catalogue, tasks and time do
not depend on the level. A case may replace the hints of Easy and Intermediate with its own (`hints` in its content).

## Case versions

`cases` (neutral ID for students, staff-only `slug`) → `case_versions` → `case_assets`. A draft can be edited; a
published version and its images cannot be changed or deleted, only archived. One version of a case is published at a
time, and there is one draft at a time. An attempt keeps the version it started with, also when the case is published
anew or archived meanwhile. `content` is `JSON`, not `JSONB`, because `JSONB` reorders keys.

```
draft ──both approvals, no errors──▶ published ──archive, or a newer version──▶ archived ──restore──▶ published
```

- **Editing** (`cases.html`, `api/editor.py`) saves the whole draft with the `revision` it was based on; a stale one is
  refused. `api/authoring.py` decides what a draft may hold (`clean_content`, `clean_rubric`) and what stops publishing
  (`check`). Passing content through the editor unchanged keeps the patient's instructions word for word (tested).
- **Approval**: the content and the rubric are approved separately, with name and time. A change of the content
  withdraws both, a change of the rubric its own.
- **Several rows at once** (new draft with images, publishing, discarding) are database functions, see migration 006.
- **Shared cases** (no organisation, such as the first five) are changed only by a super admin.
- **Images** are written anew without hidden data (EXIF, comments).

### Word files

`api/word.py` reads paragraphs, tables and pictures. It refuses macros, passwords, XML entities, odd paths and files
that unpack to too much, and never follows links. `api/importer.py` sends the numbered text, without the file's name,
author, headers or pictures, to the reviewer's AI, which answers with values and the passages they come from. **A value is
taken only if those passages contain it word for word**; the rest is left out and reported. The author goes through every
note (left out, contradiction, uncertain, not placed) before the content can be approved. The provenance is kept in
`case_versions.import_report`. AI suggestions for a rubric must quote the case in the same way.

## Rubric

`case_versions.rubric`, one per version, the same at every difficulty. Used for scores from phase 5; until then the AI review
does not read it. Empty for versions published before phase 4.

- `{weights: {stage: percent}, passing_threshold, criteria}`. To be approved: weights make 100, a pass mark is set (never by
  the program), and every stage with a weight has a criterion that always applies.
- Criterion: `{id, stage, task_id, expected, alternatives[], max_points, partial_credit, applies_when, critical, image, orders[],
  evidence}`. `id` stays the same in later versions. `task_id` is a written answer of that stage, `image` the `source_path` of an
  image to describe, `orders` catalogue keys the student must have ordered. `critical` marks a mistake and fails nobody.
- The written tasks stay in `cases.tasks`: five fixed conclusions, one optional question per stage in the case
  (`stages.<stage>.question`), and a description of every opened image. All are required.

## Contracts for later phases

Tables are added by the phase that uses them. Agreed shape, so that content can be prepared now:

- **Grading queue** (phase 5): one job per submitted attempt with state, number of tries and time of the next one;
  the AI evaluation is never overwritten, instructor corrections are separate rows.
- **Groups and exam sessions** (phase 6): groups and members by anonymous ID; exam with window, cases, order, limit.
