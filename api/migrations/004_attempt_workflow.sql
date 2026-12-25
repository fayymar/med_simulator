-- Phase 2: the server keeps the clock, the stages and the answers of an attempt.
--
-- Run after 003 and BEFORE the phase 2 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase2.md.

BEGIN;

-- `allocation` is NULL for attempts started before phase 2: they have no server clock,
-- and the page they were started on may still finish them.
ALTER TABLE medsim_en.attempts
  ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'practice' CHECK (mode IN ('practice', 'exam')),
  -- {stage: seconds}, 25 minutes in total; fixed at the start.
  ADD COLUMN IF NOT EXISTS allocation JSONB,
  -- The stage being worked on. NULL once the work is submitted.
  ADD COLUMN IF NOT EXISTS stage TEXT
    CHECK (stage IN ('anamnesis', 'exam', 'preliminary_diagnosis', 'labs', 'final')),
  -- Time used = active_seconds + (now - clock_started_at). clock_started_at is NULL while paused.
  ADD COLUMN IF NOT EXISTS active_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS clock_started_at TIMESTAMPTZ,
  -- When the 25 minutes run out if nothing is paused. NULL while paused.
  ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ,
  -- {stage: {seconds, ended: completed | timeout | annulled, missing: [task IDs]}} for finished stages.
  ADD COLUMN IF NOT EXISTS stage_log JSONB NOT NULL DEFAULT '{}'::jsonb,
  -- {stage: {task ID: text}}, saved while the student types.
  ADD COLUMN IF NOT EXISTS answers JSONB NOT NULL DEFAULT '{}'::jsonb,
  -- The browser page that may change the attempt: the last one that opened it.
  ADD COLUMN IF NOT EXISTS page_id UUID,
  -- Grows with every change, so that two changes at once cannot overwrite each other.
  ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 0,
  -- An annulled attempt keeps its answers and review but no longer counts.
  ADD COLUMN IF NOT EXISTS voided_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS voided_by UUID REFERENCES medsim_en.admins(id),
  ADD COLUMN IF NOT EXISTS void_reason TEXT;

CREATE INDEX IF NOT EXISTS attempts_running_idx
  ON medsim_en.attempts(expires_at) WHERE status = 'in_progress' AND allocation IS NOT NULL;

-- Starting the same case twice (a double click, a second tab) must not make two attempts.
CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_unfinished_idx
  ON medsim_en.attempts(student_id, case_version_id) WHERE status = 'in_progress' AND allocation IS NOT NULL;

-- Submitted work cannot be changed or reopened; only its review and annulment are added.
CREATE OR REPLACE FUNCTION medsim_en.protect_submitted_attempt() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF OLD.status <> 'in_progress' AND
     (NEW.status = 'in_progress' OR
      (NEW.student_id, NEW.case_version_id, NEW.blocks, NEW.answers, NEW.stage_log, NEW.allocation,
       NEW.diagnosis, NEW.treatment_plan, NEW.started_at, NEW.finished_at, NEW.duration_seconds)
      IS DISTINCT FROM
      (OLD.student_id, OLD.case_version_id, OLD.blocks, OLD.answers, OLD.stage_log, OLD.allocation,
       OLD.diagnosis, OLD.treatment_plan, OLD.started_at, OLD.finished_at, OLD.duration_seconds)) THEN
    RAISE EXCEPTION 'Submitted work cannot be changed';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS attempts_submitted_immutable ON medsim_en.attempts;
CREATE TRIGGER attempts_submitted_immutable BEFORE UPDATE ON medsim_en.attempts
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_submitted_attempt();

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;

COMMIT;

-- The Data API must see the new columns at once.
NOTIFY pgrst, 'reload schema';
