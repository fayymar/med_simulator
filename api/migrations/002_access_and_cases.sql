-- Phase 1: roles, sessions, student access tokens, private versioned cases, attempts kept on the server.
--
-- Run after 001_baseline.sql and BEFORE the phase 1 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase1.md.

BEGIN;

-- ── Accounts ─────────────────────────────────────────
ALTER TABLE medsim_en.admins ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'instructor'
  CHECK (role IN ('instructor', 'super_admin'));

-- Students created for token sign-in have no password.
ALTER TABLE medsim_en.students ALTER COLUMN password_hash DROP NOT NULL;
ALTER TABLE medsim_en.students ALTER COLUMN password_salt DROP NOT NULL;

-- One row per issued token. Only the SHA-256 digest is stored: tokens are random
-- (about 99 bits), so a slow password hash would add nothing.
CREATE TABLE IF NOT EXISTS medsim_en.student_tokens (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  student_id UUID NOT NULL REFERENCES medsim_en.students(id) ON DELETE CASCADE,
  token_hash TEXT UNIQUE NOT NULL,
  issued_by UUID REFERENCES medsim_en.admins(id),
  issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  last_used_at TIMESTAMPTZ,
  revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS student_tokens_student_id_idx ON medsim_en.student_tokens(student_id);
-- A student has at most one token in force.
CREATE UNIQUE INDEX IF NOT EXISTS student_tokens_one_active_idx
  ON medsim_en.student_tokens(student_id) WHERE revoked_at IS NULL;

-- Browser sessions of students and staff. The cookie holds the secret, the table its digest.
CREATE TABLE IF NOT EXISTS medsim_en.sessions (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  token_hash TEXT UNIQUE NOT NULL,
  student_id UUID REFERENCES medsim_en.students(id) ON DELETE CASCADE,
  admin_id UUID REFERENCES medsim_en.admins(id) ON DELETE CASCADE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  CHECK (num_nonnulls(student_id, admin_id) = 1)
);
CREATE INDEX IF NOT EXISTS sessions_student_id_idx ON medsim_en.sessions(student_id);
CREATE INDEX IF NOT EXISTS sessions_admin_id_idx ON medsim_en.sessions(admin_id);

-- Who did what. Never contains tokens or passwords. Rows cannot be changed or deleted.
CREATE TABLE IF NOT EXISTS medsim_en.audit_log (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  admin_id UUID REFERENCES medsim_en.admins(id),
  organization_id UUID REFERENCES medsim_en.organizations(id),
  action TEXT NOT NULL,
  details JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- ── Cases ────────────────────────────────────────────
-- cases.id is what a student sees; slug names the diagnosis and is for staff only.
CREATE TABLE IF NOT EXISTS medsim_en.cases (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim_en.organizations(id),  -- NULL: available to every organisation
  slug TEXT UNIQUE NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0,
  is_active BOOLEAN NOT NULL DEFAULT true,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS medsim_en.case_versions (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  case_id UUID NOT NULL REFERENCES medsim_en.cases(id),
  version INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'archived')),
  specialty TEXT NOT NULL DEFAULT '',
  teaser TEXT NOT NULL DEFAULT '',
  -- JSON, not JSONB: JSONB reorders keys, and the source must stay exactly as approved.
  content JSON NOT NULL,
  content_sha256 TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  published_at TIMESTAMPTZ,
  UNIQUE (case_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS case_versions_one_published_idx
  ON medsim_en.case_versions(case_id) WHERE status = 'published';

-- Images. A table rather than a storage bucket: buckets are shared with the Russian version.
CREATE TABLE IF NOT EXISTS medsim_en.case_assets (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  case_version_id UUID NOT NULL REFERENCES medsim_en.case_versions(id),
  source_path TEXT NOT NULL,   -- as written in the case content; staff only
  mime_type TEXT NOT NULL CHECK (mime_type IN ('image/png', 'image/jpeg')),
  sha256 TEXT NOT NULL,
  data_base64 TEXT NOT NULL,
  UNIQUE (case_version_id, source_path)
);

-- ── Attempts ─────────────────────────────────────────
-- Rows written by the previous version are finished and reviewed, hence the default.
ALTER TABLE medsim_en.attempts ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'completed'
  CHECK (status IN ('in_progress', 'submitted', 'completed'));
-- NULL for attempts made before cases were versioned: the version is not known and is not guessed.
ALTER TABLE medsim_en.attempts ADD COLUMN IF NOT EXISTS case_version_id UUID REFERENCES medsim_en.case_versions(id);

-- The dialogue with the AI patient, in the exact order the model sees it.
CREATE TABLE IF NOT EXISTS medsim_en.attempt_messages (
  attempt_id UUID NOT NULL REFERENCES medsim_en.attempts(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('student', 'patient')),
  content TEXT NOT NULL,
  client_id UUID,              -- set by the browser, so a question sent twice is stored once
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (attempt_id, seq),
  UNIQUE (attempt_id, client_id)
);

-- Examinations and investigations the student asked for.
CREATE TABLE IF NOT EXISTS medsim_en.attempt_orders (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  attempt_id UUID NOT NULL REFERENCES medsim_en.attempts(id) ON DELETE CASCADE,
  stage TEXT NOT NULL CHECK (stage IN ('exam', 'labs')),
  item_key TEXT NOT NULL,
  label TEXT NOT NULL,
  available BOOLEAN NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (attempt_id, stage, item_key)
);

-- ── Feedback belongs to an organisation ──────────────
ALTER TABLE medsim_en.feedback ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES medsim_en.organizations(id);
UPDATE medsim_en.feedback f SET organization_id = s.organization_id
  FROM medsim_en.students s WHERE f.student_id = s.id AND f.organization_id IS NULL;
-- Anonymous feedback stays without an organisation: only a super admin sees it.

-- ── Rules the database enforces itself ───────────────
CREATE OR REPLACE FUNCTION medsim_en.refuse_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  RAISE EXCEPTION '% on % is not allowed', TG_OP, TG_TABLE_NAME;
END $$;

DROP TRIGGER IF EXISTS audit_log_append_only ON medsim_en.audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON medsim_en.audit_log
  FOR EACH ROW EXECUTE FUNCTION medsim_en.refuse_change();

-- Once published, a version may only be archived or published again.
CREATE OR REPLACE FUNCTION medsim_en.protect_case_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF OLD.status = 'draft' THEN
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  IF TG_OP = 'DELETE' OR NEW.status = 'draft'
     OR (NEW.id, NEW.case_id, NEW.version, NEW.specialty, NEW.teaser, NEW.content::text, NEW.content_sha256)
        IS DISTINCT FROM
        (OLD.id, OLD.case_id, OLD.version, OLD.specialty, OLD.teaser, OLD.content::text, OLD.content_sha256) THEN
    RAISE EXCEPTION 'A published case version cannot be changed';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS case_versions_immutable ON medsim_en.case_versions;
CREATE TRIGGER case_versions_immutable BEFORE UPDATE OR DELETE ON medsim_en.case_versions
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_case_version();

CREATE OR REPLACE FUNCTION medsim_en.protect_case_asset() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF (TG_OP <> 'INSERT' AND EXISTS (SELECT 1 FROM medsim_en.case_versions v
                                    WHERE v.id = OLD.case_version_id AND v.status <> 'draft'))
     OR (TG_OP <> 'DELETE' AND EXISTS (SELECT 1 FROM medsim_en.case_versions v
                                       WHERE v.id = NEW.case_version_id AND v.status <> 'draft')) THEN
    RAISE EXCEPTION 'Images of a published case version cannot be changed';
  END IF;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;

DROP TRIGGER IF EXISTS case_assets_immutable ON medsim_en.case_assets;
CREATE TRIGGER case_assets_immutable BEFORE INSERT OR UPDATE OR DELETE ON medsim_en.case_assets
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_case_asset();

-- ── Access: the backend key only ─────────────────────
ALTER TABLE medsim_en.student_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.case_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.case_assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.attempt_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.attempt_orders ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON ALL TABLES IN SCHEMA medsim_en FROM anon, authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;
GRANT ALL ON ALL TABLES IN SCHEMA medsim_en TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA medsim_en TO service_role;

COMMIT;

-- The Data API must see the new tables at once.
NOTIFY pgrst, 'reload schema';
