# Deploying phase 1

**The database comes first.** Merging into `en` may deploy at once (Render builds this branch), and the new code does
not work without the new tables and imported cases. Every step on the production project needs the owner's approval.

1. **Back up** the `medsim_en` schema (the free Supabase plan makes no automatic backups):
   `pg_dump "$DATABASE_URL" --schema=medsim_en --file=medsim_en-before-phase1.sql`. Keep the file private.
2. Note the counts: `SELECT (SELECT count(*) FROM medsim_en.students), (SELECT count(*) FROM medsim_en.admins),
   (SELECT count(*) FROM medsim_en.attempts), (SELECT count(*) FROM medsim_en.feedback);`
3. Run `api/migrations/002_access_and_cases.sql` in the Supabase SQL editor. The running version keeps working.
   Repeat step 2: the counts must be the same.
4. Import the cases from a computer with the service key:
   `SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python -m api.tools.import_cases`.
   Expected: 5 cases and 10 images. It can be run again safely.
5. Choose the super admin: `UPDATE medsim_en.admins SET role = 'super_admin' WHERE login = 'ADM-01';`
6. Deploy the code (merge). `ALLOWED_ORIGINS` is no longer used. No new variable is required.
   A case that somebody is taking at that moment is lost, so choose a quiet time.
7. Check: sign in as an instructor, issue a token to one test student, take one case to the end.
   `/cases/index.json` must answer 404.
8. Run `api/migrations/003_remove_raw_staff_tokens.sql`.
9. Issue tokens to the class: `admin.html` → **Issue access tokens**. The downloaded file is the only copy.

## Rolling back

Deploy the previous commit in Render. The new tables may stay: the previous version ignores them and can still save
attempts (checked in `tests/test_migrations.py`). Instructors sign in again, and students who already
use tokens go back to their old passwords. The previous version also lists attempts that were started but not finished.
Case files become public again, as before.

Do not drop the new tables: they hold students' work.

## Known limits

- The five cases have been public in Git, with answers, and stay there. This phase stops the site from showing them; it
  does not make them secret again. Taking them out of the repository is the owner's decision (the tests and the
  import read them from there).
- Checked on 2026-12-25 on a separate staging copy (real Supabase, Render free plan, Claude Haiku): the migrations over
  rows of the previous version, the import, one case from sign-in to the review, the instructor's view and revoking a
  token. Not checked there: Groq, a rollback, and a whole class using the AI at once.
- The Render free plan is too slow for a class. With 50 students acting at the same moment nothing failed, but answers
  without any AI took 10-15 seconds, because the instance used all of its processor share (0.15 CPU).
- Rate limits are counted in one process. With several Render instances each counts separately.
