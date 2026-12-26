-- Phase 6: groups of students, access to practice, exams.
--
-- Run after 007 and BEFORE the phase 6 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase6.md.

BEGIN;

-- ── Groups ───────────────────────────────────────────
CREATE TABLE IF NOT EXISTS medsim_en.groups (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID NOT NULL REFERENCES medsim_en.organizations(id),
  name TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (organization_id, name)
);

CREATE TABLE IF NOT EXISTS medsim_en.group_members (
  group_id UUID NOT NULL REFERENCES medsim_en.groups(id) ON DELETE CASCADE,
  student_id UUID NOT NULL REFERENCES medsim_en.students(id) ON DELETE CASCADE,
  PRIMARY KEY (group_id, student_id)
);
CREATE INDEX IF NOT EXISTS group_members_student_id_idx ON medsim_en.group_members(student_id);

-- Adds anonymous IDs and puts them into groups: p_rows is [{"login": ..., "group": ... or null}]. All or nothing.
-- What exists already stays as it is, so the same file can be sent twice. With p_only_new an existing ID is an error.
-- SQLSTATE PT409 makes the Data API answer 409.
CREATE OR REPLACE FUNCTION medsim_en.import_students(p_organization UUID, p_rows JSONB, p_only_new BOOLEAN)
RETURNS INTEGER LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  added INTEGER;
BEGIN
  INSERT INTO medsim_en.students (organization_id, login)
    SELECT DISTINCT p_organization, r ->> 'login' FROM jsonb_array_elements(p_rows) r
    ON CONFLICT (login) DO NOTHING;
  GET DIAGNOSTICS added = ROW_COUNT;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(p_rows) r JOIN medsim_en.students s ON s.login = r ->> 'login'
             WHERE s.organization_id IS DISTINCT FROM p_organization)
     OR (p_only_new AND added <> (SELECT COUNT(DISTINCT r ->> 'login') FROM jsonb_array_elements(p_rows) r)) THEN
    RAISE EXCEPTION 'Some of these IDs are taken' USING ERRCODE = 'PT409';
  END IF;
  INSERT INTO medsim_en.groups (organization_id, name)
    SELECT DISTINCT p_organization, r ->> 'group' FROM jsonb_array_elements(p_rows) r WHERE r ->> 'group' IS NOT NULL
    ON CONFLICT (organization_id, name) DO NOTHING;
  INSERT INTO medsim_en.group_members (group_id, student_id)
    SELECT DISTINCT g.id, s.id FROM jsonb_array_elements(p_rows) r
      JOIN medsim_en.groups g ON g.organization_id = p_organization AND g.name = r ->> 'group'
      JOIN medsim_en.students s ON s.login = r ->> 'login'
    ON CONFLICT DO NOTHING;
  RETURN added;
END $$;

-- ── Copies of cases ──────────────────────────────────
-- A copy shows the same patient and the same answers as its original. All of them have one family_id, so that an exam
-- on one closes practice of the others too. A case that is not a copy begins a family of its own.
ALTER TABLE medsim_en.cases ADD COLUMN IF NOT EXISTS family_id UUID NOT NULL DEFAULT gen_random_uuid();
CREATE INDEX IF NOT EXISTS cases_family_id_idx ON medsim_en.cases(family_id);

-- Copies made since phase 4 are known from the log: `case` is the slug of the copy, `copied_from` a version.
-- In the order they were made, because a copy can be copied again.
DO $$
DECLARE
  made RECORD;
BEGIN
  FOR made IN SELECT details ->> 'case' AS slug, (details ->> 'copied_from')::UUID AS origin FROM medsim_en.audit_log
      WHERE action = 'case_draft_created' AND details ->> 'copied_from' IS NOT NULL ORDER BY id LOOP
    UPDATE medsim_en.cases c SET family_id = o.family_id
      FROM medsim_en.case_versions v JOIN medsim_en.cases o ON o.id = v.case_id
      WHERE c.slug = made.slug AND v.id = made.origin AND c.family_id <> o.family_id;
  END LOOP;
END $$;

-- As in 006, and now a new case made from a version joins the family of its case.
CREATE OR REPLACE FUNCTION medsim_en.create_case_draft(
  p_case_id UUID, p_organization_id UUID, p_slug TEXT, p_from UUID, p_admin UUID,
  p_title TEXT, p_specialty TEXT, p_teaser TEXT, p_content JSON, p_sha256 TEXT, p_rubric JSON, p_report JSON)
RETURNS UUID LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  target UUID := p_case_id;
  draft UUID;
BEGIN
  IF target IS NULL THEN
    INSERT INTO medsim_en.cases (organization_id, slug, sort_order, family_id)
      VALUES (p_organization_id, p_slug, (SELECT COALESCE(MAX(sort_order), -1) + 1 FROM medsim_en.cases),
              COALESCE((SELECT c.family_id FROM medsim_en.cases c JOIN medsim_en.case_versions v ON v.case_id = c.id
                        WHERE v.id = p_from), gen_random_uuid()))
      RETURNING id INTO target;
  ELSE
    PERFORM 1 FROM medsim_en.cases WHERE id = target FOR UPDATE;
    IF EXISTS (SELECT 1 FROM medsim_en.case_versions WHERE case_id = target AND status = 'draft') THEN
      RAISE EXCEPTION 'This case already has a draft' USING ERRCODE = 'PT409';
    END IF;
  END IF;
  INSERT INTO medsim_en.case_versions (case_id, version, status, title, specialty, teaser, content, content_sha256,
                                       rubric, import_report, updated_at, updated_by)
    VALUES (target, (SELECT COALESCE(MAX(version), 0) + 1 FROM medsim_en.case_versions WHERE case_id = target), 'draft',
            p_title, p_specialty, p_teaser, p_content, p_sha256, p_rubric, p_report, NOW(), p_admin)
    RETURNING id INTO draft;
  INSERT INTO medsim_en.case_assets (case_version_id, source_path, mime_type, sha256, data_base64)
    SELECT draft, source_path, mime_type, sha256, data_base64 FROM medsim_en.case_assets WHERE case_version_id = p_from;
  RETURN draft;
END $$;

-- ── Practice ─────────────────────────────────────────
-- Which cases an organisation opens for practice. Without a row a case is open to everyone at every level.
CREATE TABLE IF NOT EXISTS medsim_en.practice_access (
  organization_id UUID NOT NULL REFERENCES medsim_en.organizations(id),
  case_id UUID NOT NULL REFERENCES medsim_en.cases(id) ON DELETE CASCADE,
  access TEXT NOT NULL CHECK (access IN ('everyone', 'selected', 'nobody')),
  -- Used when access is 'selected'.
  group_ids UUID[] NOT NULL DEFAULT '{}',
  student_ids UUID[] NOT NULL DEFAULT '{}',
  levels TEXT[] NOT NULL CHECK (levels <@ ARRAY['easy', 'intermediate', 'advanced'] AND cardinality(levels) > 0),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_by UUID REFERENCES medsim_en.admins(id),
  PRIMARY KEY (organization_id, case_id)
);

-- ── Exams ────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS medsim_en.exam_sessions (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID NOT NULL REFERENCES medsim_en.organizations(id),
  title TEXT NOT NULL,
  instructions TEXT NOT NULL DEFAULT '',
  -- A case can be started from opens_at until closes_at; a started one always gets its 25 minutes.
  opens_at TIMESTAMPTZ NOT NULL,
  closes_at TIMESTAMPTZ NOT NULL,
  timezone TEXT NOT NULL,  -- IANA name: in which the instructor wrote the times and the student reads them
  case_order TEXT NOT NULL CHECK (case_order IN ('fixed', 'random')),
  attempt_limit INTEGER NOT NULL DEFAULT 1 CHECK (attempt_limit BETWEEN 1 AND 20),  -- of the whole exam
  -- While the exam is open its cases cannot be practised by the participants.
  locks_practice BOOLEAN NOT NULL DEFAULT true,
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'assigned', 'cancelled')),
  revision INTEGER NOT NULL DEFAULT 0,
  created_by UUID REFERENCES medsim_en.admins(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CHECK (closes_at > opens_at)
);
CREATE INDEX IF NOT EXISTS exam_sessions_organization_id_idx ON medsim_en.exam_sessions(organization_id);

-- The version and the level are pinned here: publishing or archiving a case does not change an exam.
CREATE TABLE IF NOT EXISTS medsim_en.exam_cases (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  session_id UUID NOT NULL REFERENCES medsim_en.exam_sessions(id) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  case_id UUID NOT NULL REFERENCES medsim_en.cases(id),
  case_version_id UUID NOT NULL REFERENCES medsim_en.case_versions(id),
  difficulty TEXT NOT NULL CHECK (difficulty IN ('easy', 'intermediate', 'advanced')),
  difficulty_version INTEGER NOT NULL,
  UNIQUE (session_id, position),
  UNIQUE (session_id, case_id)
);

CREATE TABLE IF NOT EXISTS medsim_en.exam_participants (
  session_id UUID NOT NULL REFERENCES medsim_en.exam_sessions(id) ON DELETE CASCADE,
  student_id UUID NOT NULL REFERENCES medsim_en.students(id),
  extra_runs INTEGER NOT NULL DEFAULT 0 CHECK (extra_runs >= 0),  -- allowed by an instructor beyond the limit
  extended_until TIMESTAMPTZ,                                     -- a later end for this student only
  PRIMARY KEY (session_id, student_id)
);
CREATE INDEX IF NOT EXISTS exam_participants_student_id_idx ON medsim_en.exam_participants(student_id);

-- One go of a student through all the cases of an exam.
CREATE TABLE IF NOT EXISTS medsim_en.exam_runs (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  session_id UUID NOT NULL,
  student_id UUID NOT NULL,
  number INTEGER NOT NULL CHECK (number > 0),
  case_order JSONB NOT NULL,  -- [exam_cases.id], drawn when the run began
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (session_id, student_id, number),
  -- Somebody who has begun cannot be taken off the exam.
  FOREIGN KEY (session_id, student_id) REFERENCES medsim_en.exam_participants(session_id, student_id)
);

DROP TRIGGER IF EXISTS exam_runs_immutable ON medsim_en.exam_runs;
CREATE TRIGGER exam_runs_immutable BEFORE UPDATE OR DELETE ON medsim_en.exam_runs
  FOR EACH ROW EXECUTE FUNCTION medsim_en.refuse_change();

-- An instructor may be changing the exam at the moment a student begins.
CREATE OR REPLACE FUNCTION medsim_en.check_exam_run() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  PERFORM 1 FROM medsim_en.exam_sessions WHERE id = NEW.session_id AND status = 'assigned' FOR SHARE;
  IF NOT FOUND
     OR (SELECT COALESCE(jsonb_agg(c ORDER BY c), '[]') FROM jsonb_array_elements_text(NEW.case_order) c)
        IS DISTINCT FROM
        (SELECT COALESCE(jsonb_agg(id::text ORDER BY id::text), '[]') FROM medsim_en.exam_cases WHERE session_id = NEW.session_id) THEN
    RAISE EXCEPTION 'This exam has changed' USING ERRCODE = 'PT409';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS exam_runs_check ON medsim_en.exam_runs;
CREATE TRIGGER exam_runs_check BEFORE INSERT ON medsim_en.exam_runs
  FOR EACH ROW EXECUTE FUNCTION medsim_en.check_exam_run();

-- Saves an exam with its cases and participants together. p_values: the columns of exam_sessions that can be edited.
-- p_cases: [{case_version_id, difficulty, difficulty_version}] in order. Once somebody has begun, the cases, their
-- order, the opening time and the limit stay, and those who have begun cannot be taken off (foreign key).
CREATE OR REPLACE FUNCTION medsim_en.save_exam(
  p_id UUID, p_revision INTEGER, p_organization UUID, p_admin UUID, p_values JSONB, p_cases JSONB, p_students JSONB)
RETURNS UUID LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  s medsim_en.exam_sessions;
  same_cases BOOLEAN := false;
BEGIN
  IF p_id IS NULL THEN
    INSERT INTO medsim_en.exam_sessions (organization_id, title, instructions, opens_at, closes_at, timezone, case_order,
                                         attempt_limit, locks_practice, created_by)
      VALUES (p_organization, p_values ->> 'title', p_values ->> 'instructions', (p_values ->> 'opens_at')::TIMESTAMPTZ,
              (p_values ->> 'closes_at')::TIMESTAMPTZ, p_values ->> 'timezone', p_values ->> 'case_order',
              (p_values ->> 'attempt_limit')::INTEGER, (p_values ->> 'locks_practice')::BOOLEAN, p_admin)
      RETURNING * INTO s;
  ELSE
    SELECT * INTO s FROM medsim_en.exam_sessions WHERE id = p_id FOR UPDATE;
    IF NOT FOUND OR s.revision <> p_revision OR s.status = 'cancelled' THEN
      RAISE EXCEPTION 'This exam has changed' USING ERRCODE = 'PT409';
    END IF;
    same_cases := p_cases IS NOT DISTINCT FROM (
      SELECT COALESCE(jsonb_agg(jsonb_build_object('case_version_id', case_version_id, 'difficulty', difficulty,
        'difficulty_version', difficulty_version) ORDER BY position), '[]') FROM medsim_en.exam_cases WHERE session_id = p_id);
    IF EXISTS (SELECT 1 FROM medsim_en.exam_runs WHERE session_id = p_id) AND NOT (
        same_cases AND s.case_order = p_values ->> 'case_order' AND s.attempt_limit = (p_values ->> 'attempt_limit')::INTEGER
        AND s.opens_at = (p_values ->> 'opens_at')::TIMESTAMPTZ) THEN
      RAISE EXCEPTION 'Somebody has begun this exam' USING ERRCODE = 'PT409';
    END IF;
    UPDATE medsim_en.exam_sessions SET title = p_values ->> 'title', instructions = p_values ->> 'instructions',
      opens_at = (p_values ->> 'opens_at')::TIMESTAMPTZ, closes_at = (p_values ->> 'closes_at')::TIMESTAMPTZ,
      timezone = p_values ->> 'timezone', case_order = p_values ->> 'case_order',
      attempt_limit = (p_values ->> 'attempt_limit')::INTEGER, locks_practice = (p_values ->> 'locks_practice')::BOOLEAN,
      revision = revision + 1, updated_at = NOW() WHERE id = p_id;
  END IF;
  IF NOT same_cases THEN
    DELETE FROM medsim_en.exam_cases WHERE session_id = s.id;
    INSERT INTO medsim_en.exam_cases (session_id, position, case_id, case_version_id, difficulty, difficulty_version)
      SELECT s.id, c.n, v.case_id, v.id, c.value ->> 'difficulty', (c.value ->> 'difficulty_version')::INTEGER
        FROM jsonb_array_elements(p_cases) WITH ORDINALITY AS c(value, n)
        JOIN medsim_en.case_versions v ON v.id = (c.value ->> 'case_version_id')::UUID;
  END IF;
  DELETE FROM medsim_en.exam_participants p WHERE p.session_id = s.id
    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(p_students) x WHERE x::UUID = p.student_id);
  INSERT INTO medsim_en.exam_participants (session_id, student_id)
    SELECT s.id, x::UUID FROM jsonb_array_elements_text(p_students) x ON CONFLICT DO NOTHING;
  RETURN s.id;
END $$;

-- ── Attempts at an exam ──────────────────────────────
ALTER TABLE medsim_en.attempts
  ADD COLUMN IF NOT EXISTS exam_run_id UUID REFERENCES medsim_en.exam_runs(id),
  ADD COLUMN IF NOT EXISTS exam_case_id UUID REFERENCES medsim_en.exam_cases(id),
  DROP CONSTRAINT IF EXISTS attempts_exam_has_run,
  ADD CONSTRAINT attempts_exam_has_run CHECK (
    (mode = 'exam') = (exam_run_id IS NOT NULL) AND (exam_run_id IS NULL) = (exam_case_id IS NULL));

-- Each case once in a run; an annulled attempt can be made again.
CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_per_exam_case_idx
  ON medsim_en.attempts(exam_run_id, exam_case_id) WHERE voided_at IS NULL;
-- One case at a time.
CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_running_in_exam_idx
  ON medsim_en.attempts(exam_run_id) WHERE status = 'in_progress';
-- The rule of phase 2 is now for practice only: an unfinished practice must not stop the exam of the same case.
CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_unfinished_practice_idx ON medsim_en.attempts(student_id, case_version_id)
  WHERE status = 'in_progress' AND allocation IS NOT NULL AND mode = 'practice';
DROP INDEX IF EXISTS medsim_en.attempts_one_unfinished_idx;

CREATE OR REPLACE FUNCTION medsim_en.protect_exam_attempt() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF (NEW.mode, NEW.exam_run_id, NEW.exam_case_id) IS DISTINCT FROM (OLD.mode, OLD.exam_run_id, OLD.exam_case_id) THEN
    RAISE EXCEPTION 'An attempt cannot be moved into or out of an exam';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS attempts_exam_immutable ON medsim_en.attempts;
CREATE TRIGGER attempts_exam_immutable BEFORE UPDATE ON medsim_en.attempts
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_exam_attempt();

-- ── Access: the backend key only ─────────────────────
ALTER TABLE medsim_en.groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.group_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.practice_access ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.exam_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.exam_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.exam_participants ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.exam_runs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA medsim_en FROM anon, authenticated;
GRANT ALL ON medsim_en.groups, medsim_en.group_members, medsim_en.practice_access, medsim_en.exam_sessions,
  medsim_en.exam_cases, medsim_en.exam_participants, medsim_en.exam_runs TO service_role;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION
  medsim_en.import_students(UUID, JSONB, BOOLEAN),
  medsim_en.save_exam(UUID, INTEGER, UUID, UUID, JSONB, JSONB, JSONB) TO service_role;

COMMIT;

-- The Data API must see the new tables, columns and functions at once.
NOTIFY pgrst, 'reload schema';
