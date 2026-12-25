# Risk register

| ID | Risk | Likelihood / impact | Mitigation | Owner |
|---|---|---|---|---|
| R-01 | Case answers already public on GitHub (public repo) | Certain / high for exam integrity | D-01: make the repo private, move canonical cases out of git, treat current 5 cases as exposed for exam use | Owner |
| R-02 | Patient behaviour drifts during refactor | Medium / high | Golden payload digests in CI-able tests; payload built from the same template; owner-approved changes only | Engineering |
| R-03 | Full scope does not fit the pilot date (2027-02-12) | High / high | Phase order: security and core attempts first; report weekly; fallback group of 10–12 students | Owner + engineering |
| R-04 | Faculty review of 15 profiles/rubrics not ready | Medium / high | Drafts from source with provenance early (Phase 4); publish blocked without approval | Faculty |
| R-05 | Groq free tier limits (≈200K tokens/day, 8K/min) cannot serve a class | Certain on free tier / high | Paid Developer tier before tests with groups; measure in Phase 8 | Owner |
| R-06 | Render free instance sleeps and shares 750 h/month | Medium / medium | UptimeRobot keeps it awake; Starter plan for the pilot | Owner |
| R-07 | No staging environment; live checks would touch production data | High / high | Separate staging schema + Render service before Phase 8 smoke tests | Owner |
| R-08 | Supabase free project pauses or hits limits | Low / medium | Keep-alive workflow and UptimeRobot; monitor | Owner |
| R-09 | Migration to new schema loses legacy attempts | Low / high | Additive migrations, legacy adapter, dry run on a copy, rollback rehearsal | Engineering |
| R-10 | Text model asked about images it cannot see | Medium / medium | Image tasks graded against faculty-approved descriptions only; never claim the model saw the image | Engineering + faculty |
