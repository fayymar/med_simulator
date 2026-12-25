# Deploying phase 5

**The database comes first**: merging into `en` deploys at once, and the new code does not work without the new tables.
Every step on the production project needs the owner's approval. No new environment variable is required.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. **Back up** the `medsim_en` schema, as in `deploy-phase1.md`, and note the number of attempts, by status, and of case versions.
3. Run `api/migrations/007_grading.sql` in the Supabase SQL editor. The running version keeps working; the numbers must be the same.
   Submitted attempts whose review never succeeded get a job: `SELECT state, count(*) FROM medsim_en.grading_jobs GROUP BY state`.
4. Deploy the code (merge). These jobs are then done at once, with one request to the AI each.
5. Check: take a case to the end as a student. Without a rubric the review looks as before. The logs have no "Grading" warnings.

Scores appear only for cases whose published version has a rubric, and only in attempts started with that version.

## Settings (optional)

`GRADERS` (8): evaluations at the same time. `GRADING_RETRY_SECONDS` (10,30,120,600): pauses between the tries.
`GRADING_CHECK_SECONDS` (5), `GRADING_WAIT_SECONDS` (15). With Groq's free limit set `GRADERS=1`.

## Rolling back

Deploy the previous commit **with the new `api/difficulty.json`**: attempts started meanwhile are bound to version 2 of the rules,
which the previous version does not know, and it fails on them otherwise. The file only adds a version. The new tables, columns and triggers may stay. The previous version shows an evaluation with scores as
two lists, without the scores, and makes reviews when the student opens the attempt. Attempts of cases with a rubric that it reviews
get no score later either: the first evaluation stays. Jobs of the meantime are closed when the new code is back.
