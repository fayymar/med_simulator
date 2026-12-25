-- Phase 3: difficulty levels and requests in the student's own words.
--
-- Run after 004 and BEFORE the phase 3 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase3.md.

BEGIN;

-- Both are NULL for attempts started before phase 3. They are fixed at the start.
ALTER TABLE medsim_en.attempts
  ADD COLUMN IF NOT EXISTS difficulty TEXT CHECK (difficulty IN ('easy', 'intermediate', 'advanced')),
  -- Which version of the rules in api/difficulty.json the attempt follows.
  ADD COLUMN IF NOT EXISTS difficulty_version INTEGER,
  DROP CONSTRAINT IF EXISTS attempts_difficulty_has_rules,
  ADD CONSTRAINT attempts_difficulty_has_rules CHECK ((difficulty IS NULL) = (difficulty_version IS NULL));

-- The student's own wording, when an item was not picked from the catalogue. If the wording matches
-- nothing in the catalogue, item_key is 'own:<wording>' and available is false.
ALTER TABLE medsim_en.attempt_orders ADD COLUMN IF NOT EXISTS requested_as TEXT;

-- The level cannot be changed once the attempt has started.
CREATE OR REPLACE FUNCTION medsim_en.protect_difficulty() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF (NEW.difficulty, NEW.difficulty_version) IS DISTINCT FROM (OLD.difficulty, OLD.difficulty_version) THEN
    RAISE EXCEPTION 'The difficulty of a started attempt cannot be changed';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS attempts_difficulty_immutable ON medsim_en.attempts;
CREATE TRIGGER attempts_difficulty_immutable BEFORE UPDATE ON medsim_en.attempts
  FOR EACH ROW EXECUTE FUNCTION medsim_en.protect_difficulty();

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;

COMMIT;

-- The Data API must see the new columns at once.
NOTIFY pgrst, 'reload schema';
