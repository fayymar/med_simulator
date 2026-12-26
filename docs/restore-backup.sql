-- Puts the tables of medsim_en back as they were when the copy was made. See docs/restore-backup.md BEFORE running it.
-- Everything written after the copy is lost. Replace MEDSIM_BACKUP (once, below) with the schema that holds the copy.
-- Tables the copy does not have, because they are newer than it, become empty. All or nothing: an error changes nothing.

BEGIN;
SET LOCAL session_replication_role = replica;  -- without the triggers that protect submitted work and published cases

DO $$
DECLARE
  copy TEXT := 'MEDSIM_BACKUP';
  t RECORD;
  columns TEXT;
  wrong BIGINT;
BEGIN
  IF to_regclass(format('%I.attempts', copy)) IS NULL THEN
    RAISE EXCEPTION 'There is no copy in the schema %', copy;
  END IF;
  EXECUTE (SELECT 'TRUNCATE ' || string_agg(format('medsim_en.%I', tablename), ', ') FROM pg_tables WHERE schemaname = 'medsim_en');

  FOR t IN SELECT c.tablename AS name FROM pg_tables c JOIN pg_tables m ON m.schemaname = 'medsim_en' AND m.tablename = c.tablename
           WHERE c.schemaname = copy LOOP
    -- Columns added after the copy get their default.
    SELECT string_agg(quote_ident(b.column_name), ', ') INTO columns FROM information_schema.columns b
      JOIN information_schema.columns m ON m.table_schema = 'medsim_en' AND m.table_name = b.table_name AND m.column_name = b.column_name
      WHERE b.table_schema = copy AND b.table_name = t.name;
    EXECUTE format('INSERT INTO medsim_en.%I (%s) OVERRIDING SYSTEM VALUE SELECT %s FROM %I.%I', t.name, columns, columns, copy, t.name);
  END LOOP;

  -- The next number of every counter follows the last one in use.
  FOR t IN SELECT table_name AS name, column_name AS col, pg_get_serial_sequence(format('medsim_en.%I', table_name), column_name) AS seq
           FROM information_schema.columns WHERE table_schema = 'medsim_en' AND is_identity = 'YES' LOOP
    EXECUTE format('SELECT setval(%L, COALESCE(MAX(%I), 0) + 1, false) FROM medsim_en.%I', t.seq, t.col, t.name);
  END LOOP;

  -- The links between tables were not checked while the triggers were off, so they are checked here.
  FOR t IN SELECT k.conrelid::regclass AS child, k.confrelid::regclass AS parent, k.conname AS name,
             (SELECT string_agg(format('c.%I = p.%I', a.attname, b.attname), ' AND ')
                FROM unnest(k.conkey, k.confkey) AS u(x, y)
                JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.x
                JOIN pg_attribute b ON b.attrelid = k.confrelid AND b.attnum = u.y) AS same,
             (SELECT string_agg(format('c.%I IS NOT NULL', a.attname), ' AND ')
                FROM pg_attribute a WHERE a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)) AS filled
           FROM pg_constraint k WHERE k.contype = 'f' AND k.connamespace = 'medsim_en'::regnamespace LOOP
    EXECUTE format('SELECT count(*) FROM %s c WHERE %s AND NOT EXISTS (SELECT 1 FROM %s p WHERE %s)', t.child, t.filled, t.parent, t.same) INTO wrong;
    IF wrong > 0 THEN
      RAISE EXCEPTION '% rows of % break %', wrong, t.child, t.name;
    END IF;
  END LOOP;
END $$;

COMMIT;
