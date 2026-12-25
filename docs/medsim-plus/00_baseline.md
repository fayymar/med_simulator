# Phase 0 — Baseline (MedSim Plus)

Recorded 2026-12-25 (UTC). Source of requirements: `MEDSIM_PLUS_CLAUDE_CODE_MASTER_PROMPT.md` (owner upload, not committed).

## Starting point

| Item | Value |
|---|---|
| Repository | `fayymar/med_simulator` (**public** on GitHub) |
| Base branch | `en` at `5e686345e8902e15423dfa852612346d44821a26` (2026-12-24 18:15 UTC), tree `fbd52758…` |
| Feature branch | `claude/elegant-ride-cc303k`, started from `origin/en`; PR into `en`, not merged |
| Working copy | clean before Phase 0; no uncommitted user changes |
| RU version | branch `main`, schema `medsim`, keep-alive workflow in `main` — out of scope, untouched |
| AGENTS.md / CLAUDE.md | none in the repository |
| CI | none (no `.github/workflows` on `en`; the keep-alive workflow lives in `main`) |
| Live services | Render `med-simulator-en`, Supabase `medsim_en`, Groq — **not called by Phase 0** |

The audit in the master prompt names `ede2ecb0a47b6097996569ea1d14f13caef2314e` as a *tree* SHA. It is the **commit** SHA of
"English-only version…" (its tree is `e77edfbe…`). One commit has landed since: `5e68634` "Lock AI patient requests on the
server; low reasoning effort" (owner-approved on 2026-12-24). See decision D-02 about its effect on the patient baseline.

## Baseline tests (reproducible)

```bash
pip install -r requirements-dev.txt
NODE_PATH=$(npm root -g) python -m pytest tests -q
```

Requires Node with Playwright and Chromium for the browser tests. Everything runs against `tests/fakes/fake_services.py`
(fake PostgREST + fake Groq); **no real Supabase or Groq is touched, and mock results do not prove the live integration**.

Result at `5e68634` + Phase 0 test files: **10 passed, 5 xfailed** (strict).

| Suite | What it covers |
|---|---|
| `tests/api/test_baseline.py` | health, db-ping, login, staff login, reset password, chat parameters fixed by server, malformed chat, finish-attempt/history, static pages and blocked paths; 5 strict-xfail tests describing P0 gaps |
| `tests/e2e/student_flow.js` | desktop + iPhone 13: login, case list, sliders cap 25 min, timer, Cyrillic blocked, exam/labs ordering, "not available" text, images, results; instructor login, student list, attempt review |
| `tests/golden/test_patient_invariance.py` | AI-patient payload digests for 5 cases × 4 turns (see `patient_invariance.md`) |

## Audit re-verified against HEAD `5e68634`

| P | Historical observation | Status at HEAD | Evidence |
|---|---|---|---|
| P0 | No server student identity; client `student_id`, URL auto-login | **Confirmed** | `index.html` autologin via `?student_id=…&autologin=1`; `exam.html:831` reads `student_id` from URL; no student session exists |
| P0 | `/api/chat`, `/api/student-history`, `/api/attempt-detail`, `/api/finish-attempt` unprotected | **Confirmed** (chat partly hardened) | No auth on any of them (`api/main.py:160,275,383,393`). `5e68634` fixed model/params and size limits for chat, but anyone can still send any system prompt. Also `/api/feedback` POST trusts client `student_id`. xfail tests in `test_baseline.py` |
| P0 | Public `/cases` and client `buildCaseContext()/buildSystemPrompt()` expose diagnosis, key points, hidden facts | **Confirmed, wider than reported** | `StaticFiles` mount of `cases/` (`api/main.py:590`), `exam.html:456,583`. **The GitHub repository is public, so every case JSON with answers is public there too** (risk R-01) |
| P0 | AI output inserted via `innerHTML` | **Confirmed in `exam.html`** | Results screen `exam.html:1332-1337` inserts evaluator text unescaped. `index.html` and `admin.html` reviews escape it. 55 `innerHTML` uses to review in Phase 1 |
| P0 | `finish-attempt` calls Groq before saving | **Confirmed** | Groq call `api/main.py:336`, insert `:358`; a Groq failure loses the attempt |
| P1 | `nextStage/advanceBlock` allow skipping required answers; timeout loses drafts | **Skip confirmed; draft loss partly** | `nextStage()` only checks language (`exam.html:978`). Drafts live in memory only, so reload/close loses everything |
| P1 | `setInterval`, no persisted timer/state | **Confirmed** | `exam.html:933`; no server state |
| P1 | One shared Labs question; image omissions not detected | **Confirmed** | every case has one `stages.labs.question` |
| P1 | Limited catalogue/search; no Salivary cortisol | **Confirmed** | 77 catalogue keys in `exam.html`; no `salivary` anywhere; no free-text request |
| P1 | English checked mainly by alphabet | **Confirmed** | `nonEnglishLetters()` script check only |
| P1 | History and staff review incomplete | **Confirmed** | attempts keep blocks JSON; no per-task drill-down |
| P2 | Equal desktop columns, limited mobile UX | **Confirmed** | 5 equal columns |
| P2 | No Word import, difficulty, versioning, group exams | **Confirmed** | — |

### Additional findings (not in the historical audit)

| P | Finding | Evidence |
|---|---|---|
| P0 | Repository is public: case answers, rubric-like key points and images are downloadable from GitHub regardless of app fixes | `gh api repos/fayymar/med_simulator` → `private: false` |
| P1 | Staff session token stored in plain text in `admins.session_token` | `api/main.py` `require_admin` looks it up by equality |
| P1 | `organization_id` for staff lists comes from the query string; only token validity is checked | `/api/admin/students?organization_id=…` |
| P1 | Rate-limit key trusts the first `X-Forwarded-For` value (spoofable); introduced in `5e68634` to stop all users sharing one bucket behind Render's proxy | `client_ip()` |
| P1 | CSP allows `'unsafe-inline'` scripts in all pages | `<meta http-equiv="Content-Security-Policy">` |
| P2 | On a failed chat call the client stores the error text as a patient turn in the conversation | `exam.html` `sendChatMsg` |
| P2 | `LAB_GROUPS_DATA`, `renderGroupBlock`, `openCatalogModal`, `confirmCatalogModal` exist as described (`exam.html:648,1145,1165,1221`) | — |

No live security scan has been run (Strix not run). This is a static review plus local tests.
