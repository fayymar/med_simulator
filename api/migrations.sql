-- Database schema for the English version of the simulator (branch `en`).
-- Tables live in a separate schema `medsim_en` of the shared Supabase project.
-- The backend needs SUPABASE_SCHEMA=medsim_en, and `medsim_en` must be added to
-- Supabase → Project Settings → Data API → Exposed schemas.
--
-- No personal data: students and admins sign in with an issued ID and password.
-- Only service_role (the backend key) has access. RLS is enabled without
-- policies, so the public anon key cannot read these tables.

CREATE SCHEMA IF NOT EXISTS medsim_en;

CREATE TABLE IF NOT EXISTS medsim_en.organizations (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  name TEXT NOT NULL,
  slug TEXT UNIQUE NOT NULL,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Students: issued ID (e.g. STU-001) + password
CREATE TABLE IF NOT EXISTS medsim_en.students (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim_en.organizations(id),
  login TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  must_change_password BOOLEAN NOT NULL DEFAULT false,  -- set after an admin reset
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS students_organization_id_idx ON medsim_en.students(organization_id);

-- Admins / instructors: separate IDs (e.g. ADM-01) + password
CREATE TABLE IF NOT EXISTS medsim_en.admins (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim_en.organizations(id),
  login TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  session_token TEXT UNIQUE,
  session_expires_at TIMESTAMPTZ,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS medsim_en.attempts (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  student_id UUID REFERENCES medsim_en.students(id),
  organization_id UUID REFERENCES medsim_en.organizations(id),
  case_title TEXT,
  started_at TIMESTAMPTZ DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  diagnosis TEXT,
  treatment_plan TEXT,
  blocks JSONB DEFAULT '{}'::jsonb,
  evaluation JSONB,
  duration_seconds INTEGER
);
CREATE INDEX IF NOT EXISTS attempts_student_id_idx ON medsim_en.attempts(student_id);
CREATE INDEX IF NOT EXISTS attempts_organization_id_idx ON medsim_en.attempts(organization_id);

CREATE TABLE IF NOT EXISTS medsim_en.feedback (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  student_id UUID REFERENCES medsim_en.students(id) ON DELETE SET NULL,
  message TEXT NOT NULL,
  page TEXT,
  status TEXT DEFAULT 'new',
  created_at TIMESTAMPTZ DEFAULT NOW()
);

ALTER TABLE medsim_en.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.students ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.admins ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim_en.feedback ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SCHEMA medsim_en FROM anon, authenticated;
REVOKE ALL ON ALL TABLES IN SCHEMA medsim_en FROM anon, authenticated;
GRANT USAGE ON SCHEMA medsim_en TO service_role;
GRANT ALL ON ALL TABLES IN SCHEMA medsim_en TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA medsim_en TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA medsim_en GRANT ALL ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA medsim_en GRANT ALL ON SEQUENCES TO service_role;

INSERT INTO medsim_en.organizations (name, slug)
VALUES ('Patient Simulator', 'default')
ON CONFLICT (slug) DO NOTHING;

-- Accounts are not created here: generate them with api/tools/generate_accounts.py
-- (it writes a CSV with IDs and passwords and an SQL file with password hashes).
