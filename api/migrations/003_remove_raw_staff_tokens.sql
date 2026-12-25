-- Run AFTER the phase 1 code is deployed and instructors can sign in.
-- The previous version stored staff session tokens as plain text; phase 1 does not
-- read them. Safe to run more than once. After a rollback instructors simply sign in again.
UPDATE medsim_en.admins SET session_token = NULL, session_expires_at = NULL
 WHERE session_token IS NOT NULL OR session_expires_at IS NOT NULL;
