-- Phase 4: editing cases and rubrics on the site.
--
-- Run after 005 and BEFORE the phase 4 code is deployed.
-- Additive: no table, column or row is removed, and the previous version of the
-- application keeps working on this schema. Safe to run more than once.
-- See docs/deploy-phase4.md.

BEGIN;

ALTER TABLE medsim_en.case_versions
  -- For staff lists, so that they need not read the whole content.
  ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT '',
  -- {weights, passing_threshold, criteria}. NULL for versions published before phase 4.
  ADD COLUMN IF NOT EXISTS rubric JSON,
  -- For cases made from a Word file: its text, where each field came from, and what needs attention.
  ADD COLUMN IF NOT EXISTS import_report JSON,
  ADD COLUMN IF NOT EXISTS change_notes TEXT NOT NULL DEFAULT '',
  -- Grows with every change, so that two editors cannot overwrite each other.
  ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS updated_by UUID REFERENCES medsim_en.admins(id),
  -- Who confirmed the clinical content and the rubric. Cleared when either changes.
  ADD COLUMN IF NOT EXISTS content_approved_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS content_approved_by UUID REFERENCES medsim_en.admins(id),
  ADD COLUMN IF NOT EXISTS rubric_approved_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS rubric_approved_by UUID REFERENCES medsim_en.admins(id),
  ADD COLUMN IF NOT EXISTS published_by UUID REFERENCES medsim_en.admins(id);

UPDATE medsim_en.case_versions SET title = content -> 'en' ->> 'case_title'
  WHERE title = '' AND content -> 'en' ->> 'case_title' IS NOT NULL;

-- Changes to a case are made in one draft at a time.
CREATE UNIQUE INDEX IF NOT EXISTS case_versions_one_draft_idx
  ON medsim_en.case_versions(case_id) WHERE status = 'draft';

-- As before, and now also the rubric, its approval and the notes: after publication only the status changes.
CREATE OR REPLACE FUNCTION medsim_en.protect_case_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF OLD.status = 'draft' THEN
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  IF TG_OP = 'DELETE' OR NEW.status = 'draft'
     OR (NEW.id, NEW.case_id, NEW.version, NEW.specialty, NEW.teaser, NEW.content::text, NEW.content_sha256,
         NEW.rubric::text, NEW.import_report::text, NEW.change_notes, NEW.content_approved_at, NEW.content_approved_by,
         NEW.rubric_approved_at, NEW.rubric_approved_by)
        IS DISTINCT FROM
        (OLD.id, OLD.case_id, OLD.version, OLD.specialty, OLD.teaser, OLD.content::text, OLD.content_sha256,
         OLD.rubric::text, OLD.import_report::text, OLD.change_notes, OLD.content_approved_at, OLD.content_approved_by,
         OLD.rubric_approved_at, OLD.rubric_approved_by) THEN
    RAISE EXCEPTION 'A published case version cannot be changed';
  END IF;
  RETURN NEW;
END $$;

-- ── Steps that touch several rows, each done completely or not at all ──
-- SQLSTATE PT409 makes the Data API answer 409.

-- A new draft of a case, with the images of the version it starts from.
-- Without p_case_id a new case is made.
CREATE OR REPLACE FUNCTION medsim_en.create_case_draft(
  p_case_id UUID, p_organization_id UUID, p_slug TEXT, p_from UUID, p_admin UUID,
  p_title TEXT, p_specialty TEXT, p_teaser TEXT, p_content JSON, p_sha256 TEXT, p_rubric JSON, p_report JSON)
RETURNS UUID LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  target UUID := p_case_id;
  draft UUID;
BEGIN
  IF target IS NULL THEN
    INSERT INTO medsim_en.cases (organization_id, slug, sort_order)
      VALUES (p_organization_id, p_slug, (SELECT COALESCE(MAX(sort_order), -1) + 1 FROM medsim_en.cases))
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

-- Publishes an approved draft, or an archived version again. The version published until now is archived.
CREATE OR REPLACE FUNCTION medsim_en.publish_case_version(p_version UUID, p_revision INTEGER, p_admin UUID, p_notes TEXT)
RETURNS UUID LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  v medsim_en.case_versions;
BEGIN
  PERFORM 1 FROM medsim_en.cases WHERE id = (SELECT case_id FROM medsim_en.case_versions WHERE id = p_version) FOR UPDATE;
  SELECT * INTO v FROM medsim_en.case_versions WHERE id = p_version FOR UPDATE;
  IF v.id IS NULL OR v.status = 'published' OR v.revision <> p_revision THEN
    RAISE EXCEPTION 'This version has changed' USING ERRCODE = 'PT409';
  END IF;
  IF v.status = 'draft' AND (v.rubric IS NULL OR v.content_approved_at IS NULL OR v.rubric_approved_at IS NULL) THEN
    RAISE EXCEPTION 'The content and the rubric must be approved first' USING ERRCODE = 'PT409';
  END IF;
  UPDATE medsim_en.case_versions SET status = 'archived' WHERE case_id = v.case_id AND status = 'published';
  IF v.status = 'draft' THEN
    UPDATE medsim_en.case_versions SET status = 'published', change_notes = p_notes, published_at = NOW(),
      published_by = p_admin WHERE id = v.id;
  ELSE
    UPDATE medsim_en.case_versions SET status = 'published' WHERE id = v.id;
  END IF;
  RETURN v.id;
END $$;

-- Deletes a draft with its images, and the case itself if it never had another version.
CREATE OR REPLACE FUNCTION medsim_en.discard_case_draft(p_version UUID) RETURNS UUID
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  target UUID;
BEGIN
  SELECT case_id INTO target FROM medsim_en.case_versions WHERE id = p_version AND status = 'draft' FOR UPDATE;
  IF target IS NULL THEN
    RAISE EXCEPTION 'Only a draft can be discarded' USING ERRCODE = 'PT409';
  END IF;
  DELETE FROM medsim_en.case_assets WHERE case_version_id = p_version;
  DELETE FROM medsim_en.case_versions WHERE id = p_version;
  DELETE FROM medsim_en.cases c WHERE c.id = target
    AND NOT EXISTS (SELECT 1 FROM medsim_en.case_versions v WHERE v.case_id = c.id);
  RETURN p_version;
END $$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA medsim_en FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION
  medsim_en.create_case_draft(UUID, UUID, TEXT, UUID, UUID, TEXT, TEXT, TEXT, JSON, TEXT, JSON, JSON),
  medsim_en.publish_case_version(UUID, INTEGER, UUID, TEXT),
  medsim_en.discard_case_draft(UUID) TO service_role;

COMMIT;

-- The Data API must see the new columns and functions at once.
NOTIFY pgrst, 'reload schema';
