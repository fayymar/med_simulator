# Decision log

| ID | Date (UTC) | Decision | Status | Rationale / reversibility |
|---|---|---|---|---|
| D-01 | 2026-12-25 | The repository is public; case files with answers must leave the public repository (make the repo private, or keep canonical cases outside git). Until then the app stops serving them (Phase 1), but GitHub still exposes them | **Needs owner** | App-level fixes cannot hide data published on GitHub. Making the repo private is reversible; history still contains the files, so treat current answers as already exposed |
| D-02 | 2026-12-25 | Protected patient baseline = HEAD `5e68634` (temperature 0.4, `reasoning_effort: low`, `max_completion_tokens: 600`), not the audited `ede2ecb` (temperature 0.4 only) | **Needs owner confirmation** | The two params were added on 2026-12-24 at the owner's request to cut cost. The master prompt forbids changing inference parameters; reverting needs only one line. Golden digests pin the current state |
| D-03 | 2026-12-25 | Feature branch `claude/elegant-ride-cc303k` from `en`; PR into `en`, no merge by Claude | Adopted | Session branch policy; owner merges |
| D-04 | 2026-12-25 | Use a direct Postgres connection (new secret `DATABASE_URL`, Supabase connection string) for transactions, row locks and the job queue; keep PostgREST paths working during migration | **Proposed** | State machine, idempotency and durable grading need atomic transactions; PostgREST alone needs many RPC functions that local tests cannot run. Needs a new Render secret (owner) |
| D-05 | 2026-12-25 | Canonical cases stored as immutable versions in the database; seed from the existing JSON idempotently | Proposed | Versioning, pinning and private access. Existing JSON is the seed source |
| D-06 | 2026-12-25 | Legacy STU-xxx password login stays available behind a flag until tokens are issued; then disabled. UUIDs and attempts kept | Proposed | Master prompt §4: controlled cutover, no password recovery |
| D-07 | 2026-12-25 | Golden fixtures: commit digests only; full payloads stay local (git-ignored) | Adopted | Payloads contain hidden facts and the repo is public |
| D-08 | 2026-12-25 | Tests use fakes for Supabase/Groq; strict-xfail tests mark known gaps so that fixes show up as XPASS | Adopted | Deterministic, offline; mock results are not live proof |
| D-09 | 2026-12-25 | Open engineering defaults (token/session expiry, late-start semantics, composite multi-case grade, load target) will be proposed in the phase that needs them and confirmed by the owner | Open | Master prompt §18 |
