# Deploying phase 3

**The database comes first**: merging into `en` deploys at once, and the new code does not work without the new columns.
Every step on the production project needs the owner's approval. No new environment variable is required.

1. **Check that nobody is taking a case**: no requests to `/api/attempts/` in the Render logs for the last 25 minutes.
2. **Back up** the `medsim_en` schema, as in `deploy-phase1.md`, and note the number of attempts.
3. Run `api/migrations/005_difficulty_and_requests.sql` in the Supabase SQL editor. It adds three columns and a trigger;
   the running version keeps working. The number of attempts must be the same.
4. Deploy the code (merge). The cases do not change and are not imported again.
5. Check with a test student: choose a level, find "salivary cortisol", request something in own words, open a CT and
   describe it, finish, read the review. As an instructor, open that attempt.

## Pages left open during the release

- **A case being taken** goes on by the rules it started with: no level and no image descriptions.
- **The start screen**: the case does not start; reloading the page helps.

## Rolling back

Deploy the previous commit; the new columns may stay. Finished attempts stay readable. An attempt in progress goes on
without image descriptions, unless it holds a request in own words that the catalogue does not have: the previous version
cannot open it. Roll back when nobody is taking a case.
