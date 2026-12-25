# Deploying phase 6

**The database comes first**: merging into `en` deploys at once, and the new code does not work without the new tables.
Every step on the production project needs the owner's approval. No new environment variable is required.
Phase 5 (`deploy-phase5.md`) goes first, or together with this one: then run 007, then 008.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. **Back up** the `medsim_en` schema, as in `deploy-phase1.md`, and note the numbers of students, attempts by status and case versions.
3. Run `api/migrations/008_exams.sql` in the Supabase SQL editor. The running version keeps working; the numbers must be the same.
   Cases copied since phase 4 are linked to their originals: `SELECT family_id, array_agg(slug) FROM medsim_en.cases GROUP BY 1`.
4. Deploy the code (merge).
5. Check: as an instructor open "Groups" and "Exams"; make a draft exam and delete it. As a student the dashboard looks as before,
   because no exam is assigned.

## Rolling back

Deploy the previous commit; the new tables, columns and triggers may stay. The previous version knows nothing of exams: students
cannot start their next case, every case is open for practice, and results that were not published stay hidden. Do not roll back
while an exam is open.
