# Deploying phase 2

**The database comes first**: merging into `en` deploys at once, and the new code does not work without the new columns.
Every step on the production project needs the owner's approval. No new environment variable is required.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. **Back up** the `medsim_en` schema, as in `deploy-phase1.md`, and note the number of attempts.
3. Run `api/migrations/004_attempt_workflow.sql` in the Supabase SQL editor. It only adds columns, two indexes and a
   trigger, and the running version keeps working. The number of attempts must be the same.
4. Deploy the code (merge).
5. Check with a test student: start a case, type a summary, reload the page, pause and continue, finish, read the review.
   As an instructor, annul that attempt.

## Pages left open during the release

- **A case being taken**: the old page finishes its attempt and gets the review, by the old rules (its own timer).
- **The start screen**: the case does not start; reloading the page helps. Nothing is lost.
- **Later releases**: answers are on the server, and unsent text stays in the browser, so reloading is always safe. The
  page tries again by itself while the server restarts.

## Rolling back

Deploy the previous commit; the new columns may stay (checked in `tests/test_migrations.py`). Submitted work stays
readable. Attempts in progress at that moment cannot be continued in the previous version: their answers stay in the
database, and work goes on when phase 2 is deployed again (by then the 25 minutes are usually over and the work is
submitted). Annulled attempts count again in the previous version.
