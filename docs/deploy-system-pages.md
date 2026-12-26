# Deploying the pages of the super admin

Migration `009_system.sql` goes first, then the code. Merging into `en` deploys at once. Both need the owner's approval.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. Run `api/migrations/009_system.sql`. It only adds a column and a table; the version that is live keeps working.
3. Deploy the code (merge).
4. Check: sign in as the super admin and open "Administration": instructors, organisations, settings, log. Add an instructor, sign in with
   the temporary password in a private window, choose a password, then switch the account off.

If the code runs before the migration, sign-in keeps working with the usual settings, but adding instructors, changing passwords and the
page itself fail.

## Rolling back

Deploy the previous commit; the database can stay as it is. The previous version uses the usual session and token times and lets somebody
with a temporary password in without asking for a new one.

Tried on 26 December 2026 on a local copy with invented data, back to `87b3d04` and forward again: the pages of the staff, results, a practice case
begun on the new version, and the hiding of unpublished results worked; no evaluation, score or answer changed. A running attempt of a case with its own questions
showed the common questions instead, and its own again after going forward: see "Questions of a case" in `architecture.md`.

## If the only super admin forgets the password

It cannot be reset on the site. Create a hash with `api/tools/generate_accounts.py` and set it with SQL.
