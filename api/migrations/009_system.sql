-- Super admin pages: temporary passwords of the staff, and settings that can be changed on the site.
--
-- Run after 008 and BEFORE the code that needs it is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-system-pages.md.

BEGIN;

-- Set when a super admin creates an account or resets its password: the person must choose their own to sign in.
ALTER TABLE medsim_en.admins ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT false;

-- Every change adds a row with all the settings; the last row is in force. Without rows the server's defaults apply.
CREATE TABLE IF NOT EXISTS medsim_en.system_settings (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  admin_id UUID NOT NULL REFERENCES medsim_en.admins(id),
  settings JSONB NOT NULL CHECK (jsonb_typeof(settings) = 'object')
);
DROP TRIGGER IF EXISTS system_settings_append_only ON medsim_en.system_settings;
CREATE TRIGGER system_settings_append_only BEFORE UPDATE OR DELETE ON medsim_en.system_settings
  FOR EACH ROW EXECUTE FUNCTION medsim_en.refuse_change();

-- ── Access: the backend key only ─────────────────────
ALTER TABLE medsim_en.system_settings ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON medsim_en.system_settings FROM anon, authenticated;
GRANT ALL ON medsim_en.system_settings TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA medsim_en TO service_role;

COMMIT;

-- The Data API must see the new table and column at once.
NOTIFY pgrst, 'reload schema';
