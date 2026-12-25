# Deploying phase 7

**There is no migration.** The code reads the tables of phases 5 and 6, so 007 and 008 must be in the database first
(`deploy-phase5.md`, `deploy-phase6.md`). Merging into `en` deploys at once and needs the owner's approval. No new environment variable;
one new package, `xlsxwriter`, is installed by the build.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. Deploy the code (merge).
3. Check: as an instructor open "Analytics", choose a case, open one attempt from the list, and download both files. The numbers of
   attempts must agree with the page "Students".

## Rolling back

Deploy the previous commit. Nothing in the database has to change.
