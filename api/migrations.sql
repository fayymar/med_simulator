-- Схема базы тренажёра для Supabase.
-- Таблицы лежат в отдельной схеме medsim (общий проект Supabase).
-- Бэкенду нужна переменная SUPABASE_SCHEMA=medsim, а схему medsim нужно
-- добавить в Supabase → Project Settings → Data API → Exposed schemas.
--
-- Доступ только у service_role (ключ бэкенда). RLS включён без политик,
-- поэтому публичный anon-ключ к этим таблицам доступа не имеет.

CREATE SCHEMA IF NOT EXISTS medsim;

-- Организации (больницы, вузы)
CREATE TABLE IF NOT EXISTS medsim.organizations (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  name TEXT NOT NULL,
  slug TEXT UNIQUE NOT NULL,
  country TEXT DEFAULT 'UZ',
  plan TEXT DEFAULT 'starter',
  max_students INTEGER DEFAULT 30,
  subscription_end TIMESTAMPTZ,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Студенты
CREATE TABLE IF NOT EXISTS medsim.students (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim.organizations(id),
  last_name TEXT NOT NULL,
  first_name TEXT NOT NULL,
  phone TEXT UNIQUE NOT NULL,
  password_hash TEXT,
  password_salt TEXT,
  must_change_password BOOLEAN NOT NULL DEFAULT false,  -- после сброса пароля администратором
  workplace TEXT,
  region TEXT,
  city TEXT,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS students_organization_id_idx ON medsim.students(organization_id);

-- Преподаватели (админка)
CREATE TABLE IF NOT EXISTS medsim.admins (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim.organizations(id),
  username TEXT,
  full_name TEXT,
  phone TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  session_token TEXT UNIQUE,
  session_expires_at TIMESTAMPTZ,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Клинические кейсы (справочник, бэкендом пока не используется)
CREATE TABLE IF NOT EXISTS medsim.cases (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  organization_id UUID REFERENCES medsim.organizations(id),
  title TEXT NOT NULL,
  difficulty TEXT DEFAULT 'medium',
  specialty TEXT DEFAULT 'endocrinology',
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Попытки прохождения кейсов
CREATE TABLE IF NOT EXISTS medsim.attempts (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  student_id UUID REFERENCES medsim.students(id),
  organization_id UUID REFERENCES medsim.organizations(id),
  case_id UUID,
  case_title TEXT,
  started_at TIMESTAMPTZ DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  diagnosis TEXT,
  treatment_plan TEXT,
  blocks JSONB DEFAULT '{}'::jsonb,
  evaluation JSONB,
  transcript JSONB DEFAULT '[]'::jsonb,
  duration_seconds INTEGER
);
CREATE INDEX IF NOT EXISTS attempts_student_id_idx ON medsim.attempts(student_id);
CREATE INDEX IF NOT EXISTS attempts_organization_id_idx ON medsim.attempts(organization_id);

-- Обратная связь от студентов
CREATE TABLE IF NOT EXISTS medsim.feedback (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  student_id UUID REFERENCES medsim.students(id) ON DELETE SET NULL,
  phone TEXT,
  message TEXT NOT NULL,
  page TEXT,
  status TEXT DEFAULT 'new',
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Справочник анализов (поиск при назначении анализов)
CREATE TABLE IF NOT EXISTS medsim.lab_tests (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  name TEXT NOT NULL,
  aliases TEXT,
  category TEXT,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Справочник мест работы (поиск при регистрации)
CREATE TABLE IF NOT EXISTS medsim.workplaces (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  name TEXT NOT NULL,
  region TEXT,
  category TEXT,
  is_active BOOLEAN DEFAULT true,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Привязка телефона к Telegram-чату
CREATE TABLE IF NOT EXISTS medsim.telegram_links (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  phone TEXT UNIQUE NOT NULL,
  chat_id BIGINT NOT NULL,
  telegram_username TEXT,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Коды подтверждения из Telegram
CREATE TABLE IF NOT EXISTS medsim.telegram_verifications (
  id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  phone TEXT NOT NULL,
  code TEXT NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  verified BOOLEAN DEFAULT false,
  verified_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS telegram_verifications_phone_idx ON medsim.telegram_verifications(phone, created_at DESC);

-- Доступ: только service_role, RLS включён без политик для anon/authenticated
ALTER TABLE medsim.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.students ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.admins ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.lab_tests ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.workplaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.telegram_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE medsim.telegram_verifications ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SCHEMA medsim FROM anon, authenticated;
REVOKE ALL ON ALL TABLES IN SCHEMA medsim FROM anon, authenticated;
GRANT USAGE ON SCHEMA medsim TO service_role;
GRANT ALL ON ALL TABLES IN SCHEMA medsim TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA medsim TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA medsim GRANT ALL ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA medsim GRANT ALL ON SEQUENCES TO service_role;

-- Организация по умолчанию (бэкенд использует slug tashkent-endo)
INSERT INTO medsim.organizations (name, slug, max_students, subscription_end, is_active)
VALUES ('Центр эндокринологии Ташкент', 'tashkent-endo', 100, '2027-12-31', true)
ON CONFLICT (slug) DO NOTHING;

-- Для баз, созданных до появления сброса пароля
ALTER TABLE medsim.students ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT false;
