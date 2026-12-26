# Putting a backup copy of the database back

For the case that data were deleted or damaged. **Only with the owner's approval, and never as a first step**: everything written after the
copy is lost. A wrong version of the code is not a reason, because the database stays as it is when the code goes back.

A copy is a schema such as `medsim_en_backup_20261226_phase7` with the tables of `medsim_en`, made before each release.

1. Single rows are wrong: compare them with the copy and correct only these. Do not use the script.
2. Suspend the web service in Render, so that nobody writes meanwhile.
3. Keep the present state too: copy all tables into one more schema, closed to `anon` and `authenticated`, as before a release.
4. In `restore-backup.sql` replace `MEDSIM_BACKUP` with the name of the copy, and run the file as a whole. It empties the tables of `medsim_en`,
   fills them from the copy, sets the counters and checks the links between the tables. With any error nothing is changed.
5. If the copy is older than a migration, run that migration and the later ones again. They can run twice, and 007 gives
   submitted work without an evaluation its place in the queue.
6. Compare the number of rows of each table with the copy. Start the service and sign in as an instructor and as a student.

Tokens and passwords are again those of the day of the copy: tokens issued later do not work and must be issued anew.

## What was tried

On 26 December 2026 on a local PostgreSQL 16 with invented data: deleted attempts, dialogues and case versions and changed accounts came back,
every row of all 23 tables the same; submitted work was protected again; a copy with a missing student was refused and changed nothing.
The script ran as an owner of the tables who is not a superuser but may set `session_replication_role`, as is expected of `postgres` on Supabase.
A file made by `pg_dump --schema=medsim_en` gave the same database too, in an empty database that has the roles `anon`, `authenticated` and `service_role`.

Not tried: Supabase itself. Try it once on the staging database before the rehearsals.
