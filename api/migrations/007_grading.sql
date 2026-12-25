-- Phase 5: scores by rubric, a queue for the AI reviews, corrections by instructors.
--
-- Run after 006 and BEFORE the phase 5 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase5.md.

BEGIN;

ALTER TABLE medsim_en.attempts
  -- The grade in force: the AI's, or the one of the last correction. NULL without a rubric.
  ADD COLUMN IF NOT EXISTS score NUMERIC(4, 1) CHECK (score BETWEEN 0 AND 100),
  ADD COLUMN IF NOT EXISTS passed BOOLEAN,
  -- Exams (phase 6): the student sees the result only after this moment. A correction clears it.
  ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;

-- One job for each submitted attempt. It lives here, so a restart of the server loses nothing.
CREATE TABLE IF NOT EXISTS medsim_en.grading_jobs (
  attempt_id UUID PRIMARY KEY REFERENCES medsim_en.attempts(id) ON DELETE CASCADE,
  state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'running', 'failed', 'done', 'cancelled')),
  tries INTEGER NOT NULL DEFAULT 0,
  -- pending: not before this time. running: if it is still running then, the server that took it has died.
  due_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS grading_jobs_due_idx
  ON medsim_en.grading_jobs(due_at) WHERE state IN ('pending', 'running');

-- The job appears together with the submitted work, whichever way the work was submitted.
CREATE OR REPLACE FUNCTION medsim_en.queue_grading() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  INSERT INTO medsim_en.grading_jobs (attempt_id) VALUES (NEW.id) ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS attempts_queue_grading ON medsim_en.attempts;
CREATE TRIGGER attempts_queue_grading AFTER UPDATE ON medsim_en.attempts
  FOR EACH ROW WHEN (OLD.status = 'in_progress' AND NEW.status = 'submitted' AND NEW.voided_at IS NULL)
  EXECUTE FUNCTION medsim_en.queue_grading();

-- Work submitted earlier whose review never succeeded.
INSERT INTO medsim_en.grading_jobs (attempt_id)
  SELECT id FROM medsim_en.attempts WHERE status = 'submitted' AND voided_at IS NULL AND case_version_id IS NOT NULL
  ON CONFLICT DO NOTHING;

-- The AI's evaluation stays as it was given; corrections are rows of grade_revisions.
CREATE OR REPLACE FUNCTION medsim_en.protect_evaluation() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF OLD.evaluation IS NOT NULL AND NEW.evaluation IS DISTINCT FROM OLD.evaluation THEN
    RAISE EXCEPTION 'The original evaluation cannot be changed';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS attempts_evaluation_immutable ON medsim_en.attempts;
CREATE TRIGGER attempts_evaluation_immutable BEFORE UPDATE ON medsim_en.attempts
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_evaluation();

CREATE TABLE IF NOT EXISTS medsim_en.grade_revisions (
  attempt_id UUID NOT NULL REFERENCES medsim_en.attempts(id),
  number INTEGER NOT NULL CHECK (number > 0),
  admin_id UUID NOT NULL REFERENCES medsim_en.admins(id),
  -- {scores: {stage: 0-100}, total, passed} before and after.
  before JSONB NOT NULL,
  after JSONB NOT NULL,
  -- Shown to the student: {stage: text} and a general one.
  comments JSONB NOT NULL DEFAULT '{}'::jsonb,
  comment TEXT NOT NULL DEFAULT '',
  -- For the staff only.
  reason TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (attempt_id, number)
);

DROP TRIGGER IF EXISTS grade_revisions_append_only ON medsim_en.grade_revisions;
CREATE TRIGGER grade_revisions_append_only BEFORE UPDATE OR DELETE ON medsim_en.grade_revisions
  FOR EACH ROW EXECUTE FUNCTION medsim_en.refuse_change();

-- A correction and the grade in force change together. p_number is the number of the new revision:
-- if a colleague has saved one meanwhile, nothing is written. SQLSTATE PT409 makes the Data API answer 409.
CREATE OR REPLACE FUNCTION medsim_en.revise_grade(
  p_attempt UUID, p_number INTEGER, p_admin UUID, p_before JSONB, p_after JSONB, p_comments JSONB, p_comment TEXT,
  p_reason TEXT)
RETURNS UUID LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  PERFORM 1 FROM medsim_en.attempts
    WHERE id = p_attempt AND status = 'completed' AND score IS NOT NULL AND voided_at IS NULL FOR UPDATE;
  IF NOT FOUND OR p_number <> (SELECT COUNT(*) + 1 FROM medsim_en.grade_revisions WHERE attempt_id = p_attempt) THEN
    RAISE EXCEPTION 'This grade has changed' USING ERRCODE = 'PT409';
  END IF;
  INSERT INTO medsim_en.grade_revisions (attempt_id, number, admin_id, before, after, comments, comment, reason)
    VALUES (p_attempt, p_number, p_admin, p_before, p_after, p_comments, p_comment, p_reason);
  UPDATE medsim_en.attempts SET score = (p_after ->> 'total')::NUMERIC, passed = (p_after ->> 'passed')::BOOLEAN,
    published_at = NULL WHERE id = p_attempt;
  RETURN p_attempt;
END $$;

ALTER TABLE medsim_en.grading_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.grade_revisions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON medsim_en.grading_jobs, medsim_en.grade_revisions FROM anon, authenticated;
GRANT ALL ON medsim_en.grading_jobs, medsim_en.grade_revisions TO service_role;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION
  medsim_en.revise_grade(UUID, INTEGER, UUID, JSONB, JSONB, JSONB, TEXT, TEXT) TO service_role;

COMMIT;

-- The Data API must see the new columns, tables and function at once.
NOTIFY pgrst, 'reload schema';
