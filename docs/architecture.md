# Access, API and data

Status after phase 7 (analytics and files). Later phases are marked.

## Roles

| | Student | Instructor | Super admin |
|---|---|---|---|
| Cases | teaser; in an own attempt, what it has opened | own organisation; shared cases: view and copy | all, shared ones included |
| Groups, exams, access to practice | own exams, once assigned | own organisation | all; new ones in the own organisation |
| Attempts | own | own organisation; can annul and correct scores | all |
| Analytics, files with attempts | – | own organisation | all, or one organisation |
| Students, tokens, password reset | – | own organisation | all |
| Feedback | send | own organisation | all, including anonymous |
| Instructors, organisations, settings, log of actions | – | – | all |
| Own password | until the first token | yes | yes |

The server finds the user by the session cookie. IDs, roles and organisations sent by a browser are ignored.
Something outside the user's scope answers 404, as if it did not exist. Nobody becomes a super admin through
the site, and super admins cannot be switched off or reset there, so nobody can shut the last one out: see `deploy-phase1.md`.

## Sign-in

- **Access token**: 20 random characters (about 99 bits), shown once when issued. The database keeps its SHA-256
  digest. Valid for 180 days (`STUDENT_TOKEN_DAYS`, or the settings page). A new token, or revoking it, ends the student's sessions.
- **ID and password** (previous way): works for a student until their first token is issued, then never again.
  So the changeover happens student by student and needs no switch.
- **Staff**: ID and password, at least 10 characters when they choose it. A new or reset account has a temporary password, which only
  lets them choose their own (`password.html`). A change, a reset or switching the account off ends its sessions.
- **Session**: a random value in an `HttpOnly`, `Secure`, `SameSite=Strict` cookie; its digest is in `sessions`.
  12 hours (`STUDENT_SESSION_HOURS`, `STAFF_SESSION_HOURS`, or the settings page).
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
| `POST /api/attempts/{id}/review` | Waits up to 15 seconds for the result: `{evaluation, grade, correct_diagnosis}`, or 409 with the code `pending` (ask again), `failed` or `withheld`. `{retry: true}` puts a failed one into the queue again |
| `GET /api/attempts`, `GET /api/attempts/{id}` | Own results |
| `GET /api/exams`, `GET /api/exams/{id}` | Own exams: state, window, what comes next (`{run, number}`) |
| `POST /api/exams/{id}/start` | `{run, number, minutes, page}`: starts the next case, or goes on with the running one; returns the state of the attempt |
| `POST /api/feedback` | |
| `POST /api/admin/login`, `/logout`, `GET /api/admin/me` | |
| `GET /api/admin/students`, `/students/{id}/attempts` | |
| `GET /api/admin/attempts/{id}`, `/attempts/{id}/assets/{id}` | The work with `shown`: `{stage: {materials, results}}`, what the student was shown; an image of it |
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
| `POST /api/admin/attempts/{id}/grade` | `{number, scores: {stage: 0-100}, comments: {stage: text}, comment, reason}`: a correction; `number` is that of the last one seen |
| `POST /api/admin/attempts/{id}/review-again` | Puts a failed evaluation into the queue again |
| `POST /api/admin/student-tokens` | `{student_ids}` (up to 100): issues tokens, the only time they are shown |
| `POST /api/admin/students/{id}/revoke-token`, `/reset-password` | |
| `GET`, `POST /api/admin/groups`, `DELETE /api/admin/groups/{id}`, `POST .../{id}/members` | `{name}`; `{add, remove}` |
| `POST /api/admin/students/import` | `{csv, commit}`: a preview, or the import |
| `POST /api/admin/students/create` | `{count, prefix, group}`: the next free IDs |
| `GET /api/admin/practice`, `PUT /api/admin/practice/{case}` | `{access, group_ids, student_ids, levels}` |
| `GET`, `POST /api/admin/exams`, `GET`, `PUT /api/admin/exams/{id}`, `GET /api/admin/exam-options` | The whole exam with its `revision` |
| `POST /api/admin/exams/{id}/assign`, `/cancel` | `{revision}`; `assign` may answer `seen_before` |
| `POST /api/admin/exams/{id}/participants/{student}` | `{extra_runs, extended_until, reason}`: an exception for one student |
| `POST /api/admin/exams/{id}/publish` | `{attempt_ids?, early?}`: results become visible |
| `GET /api/admin/analytics`, `/attempts`, `/export.csv`, `/export.xlsx`, `/options` | Figures; the attempts behind them, 50 a page; files; what can be chosen. Filters: `mode`, `from`, `to`, `tz`, `group`, `student`, `case`, `version`, `level`, `exam`, `attempts=latest`, `organization` (super admin). The list and files also take `status`, `missed` (a criterion) and `omitted` (`stage.task`) |
| `POST /api/admin/change-password` | `{login, old_password, new_password}`: any staff member, also with a temporary password |
| `GET`, `POST /api/admin/system/staff`, `POST .../staff/{id}/reset-password`, `/active` | Super admin only, as all of `/system`. `{organization_id}`: a new instructor; the temporary password is shown once; `{active}` |
| `GET`, `POST /api/admin/system/organizations`, `PUT .../{id}` | `{name}` |
| `GET`, `PUT /api/admin/system/settings` | `{settings: {name: number}}`, all of them |
| `GET /api/admin/system/log` | `audit_log`, 50 a page. Filters: `admin`, `organization`, `from`, `to`, `before` |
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
- **Leaving a stage** needs every required answer (`cases.tasks`), checked by the server; punctuation or spaces are not an answer.
  When the time runs out nothing is required: what was saved stays, and `stage_log` lists what is missing.
- **Grace.** The last answers may arrive up to 5 seconds late. The next stage still began on time.
- **Autosave.** The page saves 2 seconds after the student stops typing, at the latest every 8 seconds, and when it is
  hidden. Until the server confirms, the text is also in `localStorage`, and it is removed on sign-out.
- **One page at a time.** The page that opened the attempt last may change it (`page_id`); others get `elsewhere`.
  `revision` stops two server processes from overwriting each other, which matters during a release.
- **Pause** is for `practice` only.
- **Students who never return**: every 30 seconds (`EXPIRY_CHECK_SECONDS`) the server submits attempts whose 25 minutes
  are over. The queue evaluates them like all others.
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
- **Checking the work**: instructors see the same results and images, taken from the case version of the attempt, with the
  student's description next to each image. They also get the report of the images (`report`), marked as not shown to the student.

## Difficulty

`api/difficulty.json` holds the rules by version, one set for all cases: hints per stage, required depth, how partly
correct answers count. An attempt keeps its level and the version of the rules (`difficulty`, `difficulty_version`),
which the database does not let anybody change. **Do not edit a version that attempts have used: add the next one.**
Version 2 adds what an answer without reasons is worth, see "Grading". The rules are a proposal, not yet approved by faculty. The patient, results, catalogue, tasks and time do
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

`case_versions.rubric`, one per version, the same at every difficulty. See "Grading".
Empty for versions published before phase 4: their attempts get a review in words, without scores.

- `{weights: {stage: percent}, passing_threshold, criteria}`. To be approved: weights make 100, a pass mark is set (never by
  the program), and every stage with a weight has a criterion that always applies.
- Criterion: `{id, stage, task_id, expected, alternatives[], max_points, partial_credit, applies_when, critical, image, orders[],
  evidence}`. `id` stays the same in later versions. `task_id` is a written answer of that stage, `image` the `source_path` of an
  image to describe, `orders` catalogue keys the student must have ordered. `critical` marks a mistake and fails nobody.

## Questions of a case

`cases.tasks` says what the student writes in each stage. All of it depends on the case version only, not on the level.

- A stage may list its questions in the content: `stages.<stage>.tasks`, `[{id, label, placeholder?, optional?}]`, in the order
  the student sees them. The author adds, words, orders and deletes them in the editor and says which may be skipped.
- Without a list the stage has the common questions (`cases.common_tasks`), plus `stages.<stage>.question` if the case has one.
  The first five cases and Word files use this. The first change in the editor turns it into a list with the same IDs.
- **The conclusion stays**: `cases.CONCLUSIONS` cannot be deleted or made optional, and it closes every stage but the last.
- **IDs are permanent.** Answers, criteria (`task_id`) and analytics refer to them. Common questions keep their IDs when they are
  reworded; added ones get `q_` and 8 hex digits, the same in every later version and copy.
- An optional answer left empty stops nobody and is not an omission. If a criterion reads it, that criterion gets 0 points: the
  editor warns about it.
- Every opened image adds its required description by itself.
- **Rollback**: code from before this feature does not know `tasks`. Once a version with such a list has been published, running
  attempts would lose their added questions and submitted ones their criteria. Archive those versions before going back.

## Grading

```
submitted ─(database trigger)─▶ job: pending ─▶ running ─▶ done, attempt completed
                                      ▲            ├─ failed, tries left ─▶ pending, after 10 s, 30 s, 2 min, 10 min
                                      └── retry ── failed after 5 tries        (annulled attempts: cancelled)
```

- **Queue** (`api/grading.py`, table `grading_jobs`): the job is made by the database in the same step that submits the work. A
  server takes up to `GRADERS` (8) jobs at once, whether or not the student is waiting. If it stops, it gives them back; if it dies,
  they are taken again after 5.5 minutes. The last two tries use the other AI provider, if it has a key; `evaluation.model` says
  which one answered. When all fail, the work stays and there is no score; the student or an instructor can ask again.
- **The correct diagnosis** is part of every result, with or without a rubric. It follows the same rules as the result: not in an
  unpublished exam, not while an exam closes the case, not for an annulled attempt.
- **Without the AI** (`api/scoring.py`): an unanswered question, a missing order and an undescribed image get 0 points, and a
  criterion that only asks for orders is counted. An image that was not opened costs points once: if another criterion of the stage
  requires the investigation that shows it, the image's own criterion does not apply; otherwise it gets 0.
- **With the AI** (`api/evaluation.py`): it gets the facts of the case, the figures the student saw, the student's work
  as data, and only the criteria still open. For each it returns points, reasons and quotes. **Points count only with a quote that
  is word for word in the right answer.** Also refused: points outside the range, a part of the points where the rubric describes
  none, "does not apply" for a criterion without a condition, a criterion judged twice or not at all. Refused criteria are asked
  about once more; if they are still wrong, the try has failed. A failure never becomes a 0.
- **Level**: the AI is not told the level. For each written answer it also says whether everything expected is there and whether the
  conclusion is supported with data of the case. The server then applies `without_reasons` of `api/difficulty.json`: at Easy a correct
  conclusion without reasons gets all the points, at Intermediate at most 75%, at Advanced at most 50%. Wrong or missing content costs
  the same at every level, and so do orders and descriptions of images. So the same judgement never gives less at an easier level.
  The shares are a proposal for the faculty. They came with version 2 of the rules: an attempt started under version 1 is
  scored without them, and any change of the shares needs a new version. The evaluation keeps the points before the level (`points_before_level`)
  and the shares used.
- **Score of a stage** = 100 × points / possible points of the criteria that apply, to one decimal, halves up. **Total** = sum of
  (score × weight) / 100, from these rounded scores, rounded in the same way. **Passed** if the total is at least the pass mark.
  A critical mistake (a `critical` criterion with 0 points) is shown and changes nothing.
- **Kept**: `attempts.evaluation` is what the AI said, with the weights, the pass mark and the criteria used; the database does not let
  anybody change it. A correction (`grade_revisions`, also unchangeable) holds the scores before and after, comments for the
  student, and who and why for the staff. `attempts.score` and `passed` are the grade in force.
- The model may judge the same work differently another time: only the arithmetic is exact.

## Groups and IDs

A student is an anonymous ID; names never enter the site. A CSV file has the columns `student_id` and `group`, and any other column
is refused. With an error in one line nothing is saved. An import only adds: it takes nobody out of a group and issues no tokens, so
the same file can be sent again. Tokens are issued on the page "Groups" or "Students" and are in one downloaded file, once.

## Practice

Without a row in `practice_access` a case is open to every student of the organisation at every level. An instructor can open it to
some groups and students only, close it, or choose the levels. An attempt already begun goes on.

## Exams

```
exam_sessions (window, order, limit) ─┬─ exam_cases (version and level pinned)
                                      └─ exam_participants ── exam_runs (one go through all cases) ── attempts, mode = exam
draft ──assign──▶ assigned ──cancel──▶ cancelled      (a draft can be deleted)
```

- **States** of a case or participant are not stored: `exams.plan` works them out from the window, the runs and the attempts: assigned,
  not_started, in_progress, submitted, processing, failed, review, published, expired, incomplete, voided. A student sees
  `submitted` for everything between the work and the publication.
- **Starting.** The server gives the next case; the page only confirms which one it has shown. Unique indexes allow one valid attempt
  per case of a run and one running case, whatever the browser sends. A random order is drawn when a run begins and stored.
- **Changing.** Once somebody has begun, the cases, their order, the opening time and the limit stay (`save_exam` checks this again
  in the database), and those who have begun cannot be taken off. Groups are copied into the exam when they are added.
- **Technical failure.** Annul the attempt: the case can be taken again in the same run. Or allow one student more attempts or a
  later end; both need a reason and go into `audit_log`.
- **Seen before.** Assigning, and adding students or cases later, stops with a list of students who have taken one of the cases before,
  at any level or version, until the instructor confirms that very list. Attempts from before phase 1 have no case version and
  cannot be found.
- **Practice during the exam.** From the opening until the closing time, and while they work on a case, participants cannot start,
  reopen or read practice of these cases (`locks_practice`). A practice that is open in a tab at that moment can be finished, but
  its result is shown only afterwards. Published results of earlier exams on these cases are closed too. What the open exam itself
  has published can be read, unless the attempt was annulled and the case can be taken again.
- **Copies.** A copy shows the same answers as its original, so `cases.family_id` is the same for both: the warning and the closing
  of practice cover the whole family. Two cases with the same patient that were typed in or imported separately are not recognised.
- **Results.** Hidden, with the title of the case, which names the diagnosis, until an instructor publishes one or all of them.
  While somebody can still start a case this needs a second confirmation. A correction hides the result until it is published again.

Chosen by us, **not yet confirmed by the owner**: a case can be started until the closing time and then gets its full 25 minutes;
the limit counts goes through the whole exam; there is no common score for several cases, only the score of each.

## Administration

`system.html`, `api/system.py`, `api/settings.py`. Three settings can be changed: how long tokens of students are valid, and how long students
and staff stay signed in. They apply to later tokens and sign-ins. `system_settings` keeps every change; the last row is in force, and without
one, or if it cannot be read, the environment variables apply. Keys and the choice of the AI stay on the server.
An organisation can be created and renamed, not switched off or deleted.

## Analytics

`analytics.html`, `api/analytics.py` (figures), `api/analytics_api.py` (filters), `api/export.py` (files). Nothing is stored: every request counts
the attempts anew, so a correction, an annulment or a publication shows at once.

- **Practice and exams are never mixed.** The mode is always one of the two.
- **Scores are averaged only inside one case version**, because each version has its own rubric. With several versions together the page
  shows the numbers of students and attempts, and the scores version by version. Levels, and versions of their rules,
  may be together, with a warning that says how many scores come from each: the same answers can score lower at a harder level.
- **Every figure says what it is made of.** Begun: attempts that are not annulled. Finished: submitted, by the student or when the time ran
  out. Graded: with a score. Average, median and "passed" are of the graded ones, by the score in force and the pass mark the attempt began with.
  Annulled, unfinished, waiting, failed and reviewed-in-words attempts have their own counts and are never a 0.
- **Students and attempts are counted apart**: "attempts passed" is of the graded attempts, "students who passed" of the students with a
  score, at least once. "Latest" keeps one attempt of each student at each case: the last finished one, or the unfinished one if there is no other.
- **Enrolled**: the active students asked about, and others who have begun; for one exam, its participants. The participants of an exam are
  also shown by state, as on the page of the exam: not started is not failed.
- **Groups** are those of today; there is no history of membership. A student in two groups counts in both.
- **Criteria** are counted by their permanent ID, as the AI judged them. Corrections change the scores of stages, not criteria.
- **Time** of a stage is without pauses; an exam has none. Attempts from before phase 2 have no stage times and are left out there.
- **Period**: when the attempt began, by days of the reader's time zone.
- **Files** hold one line per attempt of the list, with numbers and dates as such; the Excel file also has the figures of cases and criteria.
  They have anonymous IDs only, and no written answers, tokens, or reasons of the staff. Texts cannot run as formulas, also where Excel splits a CSV line at semicolons. Each download is in `audit_log`.
