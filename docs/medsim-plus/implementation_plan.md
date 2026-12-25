# MedSim Plus — implementation plan and traceability

Status legend: **Done** (merged into the feature branch with tests) · **In progress** · **Planned** · **Blocked** (needs owner or faculty).

## Approach

The existing app is evolved in place (FastAPI + static HTML/JS, Supabase `medsim_en`, Groq). Every phase ends with tests and
a report; nothing is deployed to production by this work. Work happens on a feature branch with a PR into `en` that the
owner merges.

### Target architecture (proposed; see decision log)

- **Backend modules** in `api/`: `db` (data access), `auth` (student tokens, staff login, sessions, CSRF, RBAC),
  `cases` (versions, safe DTOs, assets), `patient` (server-side assembly of the *unchanged* patient payload), `attempts`
  (state machine, clock, autosave), `catalog`, `grading` (rubrics, durable jobs, evaluator), `exams`, `analytics`,
  `authoring` (builder, DOCX import). `api/main.py` keeps the app and wiring.
- **Data access**: direct Postgres connection with transactions, unique constraints and row locks (D-04), so state
  transitions, idempotency and the grading queue are atomic. Additive, versioned SQL migrations in `api/migrations/`.
- **Cases** move from public static files to private, versioned storage (D-01, D-05). The browser receives safe DTOs only.
- **Patient**: the browser sends only the student's question; the server rebuilds the exact current payload from the pinned
  case version and the stored conversation. Equality is proven by `tests/golden` digests.

## Phases

| Phase | Deliverables | Gate | Status |
|---|---|---|---|
| 0 Baseline | audit re-check, plan, golden patient payloads, baseline tests, source issues | baseline documented, checks reproducible | **Done** (this PR) |
| 1 Security/Data | migrations draft, roles, student tokens + sessions, CSV foundation, private cases + safe DTOs + asset endpoint, XSS fixes, server-side patient payload | no unauthorised data access; golden digests equal | Planned |
| 2 Core attempts | server clock and deadlines, state machine, autosave/resume, required tasks + summaries, History reminder, durable submission | timer/race/timeout/recovery tests | Planned |
| 3 Clinical UX | unified catalogue + search + free request, salivary cortisol, image tasks, responsive workspace, English checks, difficulty runtime | 5 cases preserved, mobile tests, 3 profiles | Planned |
| 4 CMS/Rubrics | builder, DOCX import, versions, 15 draft profiles, faculty review workflow | immutable versions, validated publish, no fabricated data | Planned |
| 5 Evaluation | rubric engine, durable queue, omissions, grades, instructor revisions | rubric fixtures, failure/retry, preservation | Planned |
| 6 Exams/Access | groups, full CSV, practice policy, exam sessions, integrity warnings, publish controls | order/limits/permissions verified | Planned |
| 7 Analytics | dashboard, drill-down, CSV/XLSX | correct metrics, scoped exports | Planned |
| 8 Pilot readiness | regression, staging live smoke, migration/rollback rehearsal, load/security checks, handoff | release checklist, owner approval | Planned |

## Traceability matrix

| ID | Requirement (master prompt §) | Files / API / data | Tests | Phase | Status |
|---|---|---|---|---|---|
| R-01 | AI patient unchanged: prompt, model, params, persona, order (§2) | `exam.html buildSystemPrompt`, `/api/chat`, `api/patient` | `tests/golden/test_patient_invariance.py` | 0→1 | Baseline pinned; D-02 open |
| R-02 | Server builds the patient payload; client sends no prompt/model/params (§2) | `api/patient`, `/api/attempts/{id}/chat` | golden digests + negative tests | 1 | Planned |
| R-03 | Roles Super Admin / Instructor / Student, backend RBAC, org scope (§4) | `api/auth`, `staff`, `roles` | RBAC matrix tests, cross-org IDOR | 1 | Planned |
| R-04 | Student token only credential, hash only, rotation/revocation/expiry (§4) | `student_tokens`, `sessions` | token tests | 1 | Planned |
| R-05 | Sessions: HttpOnly Secure SameSite cookie, CSRF, logout/revoke (§4) | `api/auth` | session tests | 1 | Planned |
| R-06 | CSV anonymous IDs + groups import (preview, duplicates, row errors, idempotent, no PII) (§4) | `/api/staff/students/import` | CSV tests | 1 (base) / 6 | Planned |
| R-07 | Token export only at issue/rotation; never shown again (§4) | `/api/staff/tokens` | export tests | 1 | Planned |
| R-08 | Legacy students keep UUID/history; controlled token issue; legacy login cutover (§4) | migration `00x_*`, D-06 | migration tests | 1 | Planned |
| R-09 | Close public cases/assets/answers; safe DTOs; authorised assets (§4) | remove static `cases/`, `/api/assets/{id}` | `test_case_answers_not_public` (xfail now) | 1 | Planned |
| R-10 | Security hygiene: RLS deny, rate limits, CSP/CORS/CSRF, XSS, no-store, CSV formula injection, safe errors, audit log (§4) | middleware, `audit_log` | security tests | 1–8 | Planned |
| R-11 | Five sequential stages, completed stages read-only (§5) | `attempt_stages` state machine | state tests | 2 | Planned |
| R-12 | Configurable tasks with stable IDs; Summary/Conclusion per stage (§5) | `tasks` in case version × difficulty | required-task tests | 2 | Planned |
| R-13 | Next only when required tasks filled; server re-checks atomically (§5) | `/advance` | API + e2e | 2 | Planned |
| R-14 | Exact History reminder text (§5) | stage UI | e2e text check | 2 | Planned |
| R-15 | 25 min, student allocation ≥1 per stage, carry-over of unused time (§5) | `attempts.allocation`, deadlines | clock tests (controlled clock) | 2 | Planned |
| R-16 | Server-authoritative clock; refresh/tabs/API give no extra time (§5) | deadlines, server time | race tests | 2 | Planned |
| R-17 | Stage timeout: save drafts, record omissions, auto-advance; global expiry seals (§5) | timeout handler | timeout tests | 2 | Planned |
| R-18 | Practice pause/resume; Exam clock continues (§5) | pause endpoints | pause tests | 2 | Planned |
| R-19 | Autosave with revisions, Saved/Offline states, resume, idempotency, late-write rejection (§5) | `answer_revisions` | resilience tests | 2 | Planned |
| R-20 | Annul attempt with reason, new attempt, history kept (§5) | `/annul` | audit tests | 2/6 | Planned |
| R-21 | Unified catalogue with aliases/typos/categories, ambiguity choice (§6) | `catalog` data + search API | search tests | 3 | Planned |
| R-22 | Salivary cortisol (no value in the 5 cases) (§6) | catalogue | unavailable-text test | 3 | Planned |
| R-23 | Free-text request, exact mapping only, never sent to the AI patient (§6) | `/request` | mapping tests | 3 | Planned |
| R-24 | Results only from approved version; exact "The information you requested is not available." (§6) | `catalog` + case data | exact-text test (exists in e2e) | 3 | Partly (text exists) |
| R-25 | Log requested/resolved/unavailable, images; duplicates give no bonus (§6) | `investigation_events` | grading tests | 3/5 | Planned |
| R-26 | Image viewer zoom/pan/fullscreen via authorised assets (§6) | viewer | e2e | 3 | Planned |
| R-27 | Mandatory description task per presented image (§6) | image tasks | image-task tests | 3 | Planned |
| R-28 | Three difficulty profiles per case, same patient/facts (§7) | profiles in case version | 15-profile tests + golden digests | 3/4 | Planned |
| R-29 | Rubrics per version × difficulty, weights=100, threshold, critical flags without auto-fail (§8) | `rubrics` | rubric validation tests | 4/5 | Planned |
| R-30 | Seal immutable submission before grading; durable idempotent jobs (§8) | `submissions`, `grading_jobs` | failure/restart tests | 2/5 | Planned |
| R-31 | Deterministic coverage + validated AI JSON + server aggregation (§8) | `grading` | fixtures | 5 | Planned |
| R-32 | Grade states, retries, instructor revisions with history (§8) | `grade_revisions` | review tests | 5 | Planned |
| R-33 | Practice results immediate; Exam after publish, no leaks (§8) | publication gate | leak tests | 5/6 | Planned |
| R-34 | Responsive clinical workspace, mobile ≥40% active area, widths 320–1440 (§9) | `exam.html` layout | e2e widths | 3 | Planned |
| R-35 | English-only UI everywhere; reasonable language validation (§9) | all pages | string scan + validation tests | 3 | Partly (UI English) |
| R-36 | No-code builder; staff-only answer fields separated; preview per level (§10) | `admin` authoring | authoring tests | 4 | Planned |
| R-37 | DOCX import, safe parser, provenance, no invented facts, faculty approval (§10) | `authoring/docx` | malicious-file tests | 4 | Planned |
| R-38 | Versioning draft→publish→archive→restore; attempts pin versions (§11) | `case_versions` | version tests | 1 (model) / 4 | Planned |
| R-39 | Seed 5 cases idempotently with baseline IDs/values/assets (§11) | seed migration | seed twice test | 1 | Planned |
| R-40 | 15 draft profiles/criteria + unresolved source issues for faculty (§11) | `faculty_source_issues.md`, drafts | review checklist | 4 | Issues listed (Phase 0) |
| R-41 | Practice availability per student/group; prior-exposure warning (§12) | `practice_policies` | policy tests | 6 | Planned |
| R-42 | Exam sessions: window, cases, pinned versions, difficulty, order, attempt limit, states (§12) | `exam_sessions` … | exam tests | 6 | Planned |
| R-43 | Analytics dashboard, filters, drill-down, denominators (§13) | `analytics` | fixture metrics | 7 | Planned |
| R-44 | CSV + real XLSX export, formula-injection safe (§13) | export endpoints | export tests | 7 | Planned |
| R-45 | API/RBAC/state/data docs; migrations, backup/rollback rehearsal (§14) | `docs/medsim-plus/*` | rehearsal log | 1–8 | Planned |
| R-46 | Load/capacity checks (10/30/50 simulated students), staging live smoke (§16) | test scripts | evidence | 8 | Planned |
| R-47 | Guides, runbook, final handoff (§17) | docs | — | 8 | Planned |

## Schedule risk

Owner targets: 5 cases by 2026-12-30, test rounds to mid-January 2027, adrenal pilot 2027-02-12. The full scope (phases 1–8)
is large; realistic order is security and core attempts first (phases 1–2), then clinical UX and grading. Faculty review of
15 profiles and rubrics is on the critical path and does not depend on code. See `risk_register.md` R-03.
