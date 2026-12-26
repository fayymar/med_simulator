# Releasing phases 5, 6 and 7 together

The order for one release of everything after phase 4. Details of each phase: `deploy-phase5.md`, `deploy-phase6.md`, `deploy-phase7.md`.
**Every step marked "owner" needs the owner at the screen**: Supabase asks for a confirmation, which expires after about 60 seconds.

## 1. Staging

1. **Owner confirms:** `007_grading.sql` and `008_exams.sql` on the staging database, sent together, in this order.
2. Deploy the commit to be released to the staging service by hand (its automatic deploys are off).
3. Check with real Supabase and Haiku: one practice case to its result; a test case with a rubric to its score, and one correction; a group,
   an exam with one student, a result hidden before and shown after the publication; Analytics and both files.
4. The class of 50 (`tests/load/README.md`) needs the paid Render plan on staging. It is required before the rehearsals, not before the release.

## 2. Live site

1. **Owner approves** the release.
2. Note the counts: students, admins, attempts by status and mode, case versions.
3. **Owner confirms:** a copy of all 13 tables into a new schema `medsim_en_backup_<date>_phase7`, closed to `anon` and `authenticated`.
4. **Owner confirms:** 007 and 008, together, in this order. The running version goes on working, also for a student who is in a case. The counts must be
   the same. Work that was submitted but never evaluated now has a job in `grading_jobs`; it is done after step 6.
5. **Nobody may be taking a case**: this must return 0, otherwise wait. Look also at the Render logs of the last minutes.

   ```sql
   SELECT count(*) FROM medsim_en.attempts WHERE status = 'in_progress' AND expires_at > now();
   ```
6. Merge. Point the pull request that brought this file at `en` and merge that one: it contains the others, and the site restarts once, not four times.
7. Check: the start page, `/api/db-ping`, the log without errors; as an instructor Groups, Exams and Analytics open; as a student one practice case to its result.

## 3. Going back

The database stays as it is: do not undo 007 and 008. Only the code goes back, by deploying an earlier commit in Render. Turn automatic deploys off first,
or the next merge brings the new version back.

| When | Go back to |
|---|---|
| No attempt has been started on the new version | the last commit of phase 4, `940e46a` |
| Attempts have been started, but no exam | the last commit of phase 4 **with the new `api/difficulty.json`** |
| **Any exam attempt exists** | the last commit of phase 6 **with the fix of `api/exam_api.py` from 3a7cf76** (without it the instructor's list of exams answers HTTP 500), if only the analytics are at fault; otherwise repair forward |

- Phase 4 knows nothing of exams: **it shows students their unpublished results, with the expected answers and the diagnosis in the title.** So after the
  first exam never go back to it.
- Phase 4 without the new `difficulty.json` answers with an error (HTTP 500) for attempts bound to version 2 of the rules. Nothing is lost: they work again
  with the new code.
- The commit of phase 5 hides the results but shows the title of the case, which names the diagnosis.
- Data are damaged: compare with the copy of step 2.3 and correct single rows. Do not put the whole copy back, or everything done since is lost.

## What was rehearsed

In the night of 25 to 26 December 2026 on a local PostgreSQL 16 with PostgREST 16.8, with invented data and a stand-in for the AI. The tables, constraints, indexes, triggers and functions
of the live database were compared with migrations 001-006 (read only): the same.

- 007 and 008 together, over 100 students, 10 staff, the five cases, and attempts that were completed, submitted without an evaluation, unfinished, annulled and from before
  phase 1: every old value stayed the same, also when they ran twice. Phase 4 took a whole case on the new tables.
- A case begun on phase 4 before the migration was finished on the new version, with its draft. The work without an evaluation got one.
- Twelve starts of one exam at the same moment on two servers made one attempt.
- Going back to phases 4, 5 and 6, with the results in the table above, and forward again: a hidden result stayed hidden, and a running exam went on.
- The class of 50 on one server limited to half a processor core: an exam of 4 minutes per case with an autosave every 5 seconds, and practice with everybody finishing at once.
  No errors, every answer kept. All 50 results came within 40 seconds of the end of the work, with an AI that needs 5-9 seconds.

On 26 December 2026 on staging, with real Supabase, Render (free plan) and Haiku, one to three invented students and an invented case and rubric:

- 007 and 008 left all 160 attempts as they were; the tables and functions are those of the files.
- Word import, publication, practice for one group, five practice cases with scores in 7-10 seconds, a correction, an exam with its result hidden until the
  publication, practice and earlier results closed during the exam, analytics, CSV and Excel files.
- Scores of the same conclusions without reasons: 87.5 at Easy, 71 at Advanced; with reasons 100 at Advanced.
- Found and fixed: the instructor's list of exams answered HTTP 500 as soon as an exam existed.

Not rehearsed: a class of 50 on Render and going back on Render. The restore of a backup copy was tried locally: `restore-backup.md`.
