# Deploying phase 4

**The database comes first**: merging into `en` deploys at once, and the new code does not work without the new columns.
Every step on the production project needs the owner's approval. No new environment variable is required.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. **Back up** the `medsim_en` schema, as in `deploy-phase1.md`, and note the number of attempts and case versions.
3. Run `api/migrations/006_case_editor.sql` in the Supabase SQL editor. It adds columns, three functions and an index, and fills in
   the titles. The running version keeps working; the numbers must be the same.
4. Deploy the code (merge). The five published cases do not change and are not imported again.
5. Check as a super admin: **Cases** lists five cases; start a new version of one, look at the preview, discard the draft.
   As a student, start a case.

## Rolling back

Deploy the previous commit; the new columns and functions may stay. Cases published in the editor go on working, without their own
hints. Drafts wait in the database until the new code is back.
