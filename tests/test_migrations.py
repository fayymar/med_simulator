"""The SQL files on a real, temporary PostgreSQL server. Skipped where PostgreSQL is not installed."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import CASE_IDS, ROOT
from fakes import FakeSupabase

MIGRATIONS = ROOT / "api" / "migrations"
FILES = ["001_baseline.sql", "002_access_and_cases.sql", "003_remove_raw_staff_tokens.sql",
         "004_attempt_workflow.sql", "005_difficulty_and_requests.sql", "006_case_editor.sql",
         "007_grading.sql", "008_exams.sql", "009_system.sql"]
BINARIES = sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1:] or [
    Path(p).parent for p in [shutil.which("initdb")] if p]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    if not BINARIES:
        pytest.skip("PostgreSQL is not installed")
    # PostgreSQL refuses to run as root, as in most containers.
    user = {"user": "postgres"} if os.geteuid() == 0 else {}
    folder = Path(subprocess.run(["mktemp", "-d", "/tmp/medsim-pg-XXXXXX"], check=True, capture_output=True,
                                 text=True, **user).stdout.strip())
    options = f"-c listen_addresses='' -c unix_socket_directories={folder} -c fsync=off"

    def tool(name, *args):
        subprocess.run([BINARIES[0] / name, "-D", folder / "data", *args], check=True, cwd="/",
                       stdout=subprocess.DEVNULL, **user)
    tool("initdb", "-U", "owner", "--auth=trust")
    tool("pg_ctl", "-w", "-l", folder / "log", "-o", options, "start")
    yield folder
    tool("pg_ctl", "-m", "immediate", "stop")
    shutil.rmtree(folder)


class Refused(Exception):
    pass


@pytest.fixture
def sql(server):
    """Runs SQL in a new database that has the roles of a Supabase project; returns the rows as text."""
    def run(text, db="medsim"):
        r = subprocess.run([BINARIES[0] / "psql", "-h", server, "-U", "owner", "-d", db, "-v", "ON_ERROR_STOP=1",
                            "-qAt"], input=text, capture_output=True, text=True)
        if r.returncode:
            raise Refused(r.stderr)
        return r.stdout.splitlines()
    run("DROP DATABASE IF EXISTS medsim", "postgres")
    run("CREATE DATABASE medsim", "postgres")
    run("""DO $$ BEGIN CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role BYPASSRLS;
           EXCEPTION WHEN duplicate_object THEN NULL; END $$""")
    return run


def migrate(sql, *files):
    for name in files:
        sql((MIGRATIONS / name).read_text(encoding="utf-8"))


ORG = "(SELECT id FROM medsim_en.organizations WHERE slug = 'default')"
OLD_DATA = f"""
INSERT INTO medsim_en.students (organization_id, login, password_hash, password_salt) VALUES ({ORG}, 'STU-001', 'h', 's');
INSERT INTO medsim_en.admins (organization_id, login, password_hash, password_salt, session_token, session_expires_at)
  VALUES ({ORG}, 'ADM-01', 'h', 's', 'raw-token', NOW());
INSERT INTO medsim_en.feedback (student_id, message) SELECT id, 'signed' FROM medsim_en.students;
INSERT INTO medsim_en.feedback (message) VALUES ('anonymous');
"""
# Exactly the columns the previous version of the application writes.
OLD_ATTEMPT = """INSERT INTO medsim_en.attempts (student_id, organization_id, case_title, finished_at, diagnosis,
  treatment_plan, blocks, evaluation, duration_seconds)
  SELECT id, organization_id, 'Old case', NOW(), 'd', 'p', '{"a": 1}', '{"positive_points": []}', 60 FROM medsim_en.students;"""


def test_existing_data_survives_and_the_files_can_run_twice(sql):
    migrate(sql, FILES[0])
    sql(OLD_DATA + OLD_ATTEMPT)
    tables = ("organizations", "students", "admins", "attempts", "feedback")
    old_columns = {t: sql(f"SELECT string_agg(quote_ident(column_name), ',') FROM information_schema.columns "
                          f"WHERE table_schema = 'medsim_en' AND table_name = '{t}'")[0] for t in tables}

    def snapshot():
        return {t: sql(f"SELECT ROW({c}) FROM medsim_en.{t} ORDER BY id") for t, c in old_columns.items()}
    before = snapshot()
    migrate(sql, FILES[1], FILES[1], FILES[0], FILES[1])
    assert snapshot() == before
    assert sql("SELECT status, case_version_id IS NULL FROM medsim_en.attempts") == ["completed|t"]
    assert sql("SELECT role FROM medsim_en.admins") == ["instructor"]
    assert sql("SELECT message, organization_id IS NULL FROM medsim_en.feedback ORDER BY message") == [
        "anonymous|t", "signed|f"]

    sql(OLD_ATTEMPT)  # after a rollback the previous version can still save
    assert sql("SELECT count(*) FROM medsim_en.attempts WHERE status = 'completed'") == ["2"]
    migrate(sql, FILES[2], FILES[2])
    assert sql("SELECT session_token IS NULL, password_hash FROM medsim_en.admins") == ["t|h"]


ATTEMPT = """INSERT INTO medsim_en.attempts (student_id, organization_id, case_version_id, status, allocation, stage)
  SELECT s.id, s.organization_id, v.id, 'in_progress', {}, 'anamnesis' FROM medsim_en.students s, medsim_en.case_versions v;"""


def test_phase_2_keeps_attempts_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:3])
    sql(OLD_DATA + OLD_ATTEMPT + "INSERT INTO medsim_en.attempts (student_id, status) SELECT id, 'in_progress' FROM medsim_en.students")
    before = sql("SELECT id, status, blocks, evaluation, started_at, finished_at FROM medsim_en.attempts ORDER BY id")
    migrate(sql, FILES[3], FILES[3])
    assert sql("SELECT id, status, blocks, evaluation, started_at, finished_at FROM medsim_en.attempts ORDER BY id") == before
    assert sql("SELECT DISTINCT mode, allocation IS NULL, revision, answers FROM medsim_en.attempts") == ["practice|t|0|{}"]
    # What the previous version does: starts, submits and reviews an attempt.
    sql("""INSERT INTO medsim_en.attempts (student_id, status) SELECT id, 'in_progress' FROM medsim_en.students;
           UPDATE medsim_en.attempts SET status = 'submitted', blocks = '{"b": 2}', diagnosis = 'd' WHERE status = 'in_progress';
           UPDATE medsim_en.attempts SET status = 'completed', evaluation = '{"c": 3}' WHERE status = 'submitted';""")
    assert sql("SELECT count(*) FROM medsim_en.attempts WHERE status = 'completed'") == ["3"]


def test_phase_3_keeps_attempts_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:4])
    sql(OLD_DATA + OLD_ATTEMPT)
    sql("INSERT INTO medsim_en.attempt_orders (attempt_id, stage, item_key, label, available) "
        "SELECT id, 'labs', 'cbc', 'CBC', true FROM medsim_en.attempts")
    before = sql("SELECT id, status, blocks, evaluation FROM medsim_en.attempts")
    migrate(sql, FILES[4], FILES[4])
    assert sql("SELECT id, status, blocks, evaluation FROM medsim_en.attempts") == before
    assert sql("SELECT difficulty IS NULL, difficulty_version IS NULL FROM medsim_en.attempts") == ["t|t"]
    assert sql("SELECT label, requested_as IS NULL FROM medsim_en.attempt_orders") == ["CBC|t"]
    sql(OLD_ATTEMPT)  # the previous version can still save


def test_the_level_is_fixed_at_the_start(sql):
    migrate(sql, *FILES)
    sql(OLD_DATA)
    start = ("INSERT INTO medsim_en.attempts (student_id, status, difficulty, difficulty_version) "
             "SELECT id, 'in_progress', {} FROM medsim_en.students")
    for wrong in ("'hard', 1", "'easy', NULL", "NULL, 1"):
        with pytest.raises(Refused, match="check constraint"):
            sql(start.format(wrong))
    sql(start.format("'easy', 1"))
    for change in ("difficulty = 'advanced'", "difficulty_version = 2", "difficulty = NULL, difficulty_version = NULL"):
        with pytest.raises(Refused, match="cannot be changed"):
            sql(f"SET ROLE service_role; UPDATE medsim_en.attempts SET {change}")
    sql("SET ROLE service_role; UPDATE medsim_en.attempts SET status = 'submitted'")


def test_rules_for_attempts(sql, case):
    sql(OLD_DATA + ATTEMPT.format("'{}'"))
    with pytest.raises(Refused, match="one_unfinished"):
        sql(ATTEMPT.format("'{}'"))
    sql(ATTEMPT.format("NULL"))  # from before phase 2: any number of them
    sql("UPDATE medsim_en.attempts SET answers = '{\"a\": 1}', status = 'submitted', stage = NULL WHERE allocation IS NOT NULL")
    sql(ATTEMPT.format("'{}'"))
    submitted = "WHERE status = 'submitted'"
    for change in ("answers = '{}'", "blocks = '{\"x\": 1}'", "status = 'in_progress'", "diagnosis = 'x'", "stage_log = '{\"x\": 1}'"):
        with pytest.raises(Refused, match="cannot be changed"):
            sql(f"SET ROLE service_role; UPDATE medsim_en.attempts SET {change} {submitted}")
    sql(f"UPDATE medsim_en.attempts SET voided_at = NOW(), void_reason = 'x' {submitted}")
    sql(f"SET ROLE service_role; UPDATE medsim_en.attempts SET status = 'completed', evaluation = '{{}}' {submitted}")


def test_only_the_backend_key_has_access(sql):
    migrate(sql, *FILES)
    tables = sql("SELECT tablename FROM pg_tables WHERE schemaname = 'medsim_en'")
    assert set(tables) == set(FakeSupabase.UNIQUE)
    assert sql("SELECT count(*) FROM pg_tables WHERE schemaname = 'medsim_en' AND NOT rowsecurity") == ["0"]
    for table in tables:
        for role in ("anon", "authenticated"):
            with pytest.raises(Refused, match="permission denied"):
                sql(f"SET ROLE {role}; SELECT 1 FROM medsim_en.{table}")
        sql(f"SET ROLE service_role; SELECT 1 FROM medsim_en.{table}")


def test_fakes_know_the_same_unique_columns(sql):
    """Otherwise the other tests would accept what the real database refuses."""
    migrate(sql, *FILES)
    rows = sql("""SELECT c.relname || ':' || string_agg(a.attname, ',' ORDER BY k.n)
        FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid JOIN pg_namespace s ON s.oid = c.relnamespace
        CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(attnum, n)
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
        WHERE i.indisunique AND i.indpred IS NULL AND s.nspname = 'medsim_en' GROUP BY i.indexrelid, c.relname""")
    actual = {(t, tuple(c.split(","))) for t, c in (r.split(":") for r in rows)}
    faked = {(t, c) for t, unique in FakeSupabase.UNIQUE.items() for c in unique}
    left_out = {(t, ("id",)) for t in FakeSupabase.UNIQUE} | {("organizations", ("slug",)), ("admins", ("session_token",))}
    assert actual - left_out == faked


@pytest.fixture
def case(sql):
    """A published case with an image; the content is a real case file."""
    migrate(sql, *FILES)
    content = (ROOT / f"cases/{CASE_IDS[0]}.json").read_text(encoding="utf-8")
    sql(f"""INSERT INTO medsim_en.cases (slug) VALUES ('c');
        INSERT INTO medsim_en.case_versions (case_id, version, content, content_sha256)
          SELECT id, 1, $case${content}$case$, 'x' FROM medsim_en.cases;
        INSERT INTO medsim_en.case_assets (case_version_id, source_path, mime_type, sha256, data_base64)
          SELECT id, 'a.png', 'image/png', 'x', 'eA==' FROM medsim_en.case_versions;
        UPDATE medsim_en.case_versions SET status = 'published', published_at = NOW();""")
    return content


def test_case_content_is_stored_exactly(sql, case):
    stored = "\n".join(sql("SELECT content FROM medsim_en.case_versions"))
    assert json.dumps(json.loads(stored), ensure_ascii=False) == json.dumps(json.loads(case), ensure_ascii=False)


@pytest.mark.parametrize("change", [
    "UPDATE medsim_en.case_versions SET content = '{}'",
    "UPDATE medsim_en.case_versions SET teaser = 'x'",
    "UPDATE medsim_en.case_versions SET status = 'draft'",
    "DELETE FROM medsim_en.case_versions",
    "UPDATE medsim_en.case_assets SET data_base64 = ''",
    "DELETE FROM medsim_en.case_assets",
    "INSERT INTO medsim_en.case_assets (case_version_id, source_path, mime_type, sha256, data_base64) "
    "SELECT id, 'b.png', 'image/png', '', '' FROM medsim_en.case_versions",
])
def test_published_version_cannot_be_changed(sql, case, change):
    with pytest.raises(Refused, match="cannot be changed"):
        sql(change)


def test_version_life_cycle(sql, case):
    sql("UPDATE medsim_en.case_versions SET status = 'archived'")
    sql("""INSERT INTO medsim_en.case_versions (case_id, version, content, content_sha256)
           SELECT id, 2, '{}', 'y' FROM medsim_en.cases;
           UPDATE medsim_en.case_versions SET content = '{"a": 1}' WHERE version = 2;
           UPDATE medsim_en.case_versions SET status = 'published' WHERE version = 2;""")
    with pytest.raises(Refused, match="one_published"):
        sql("UPDATE medsim_en.case_versions SET status = 'published' WHERE version = 1")


def test_rules_for_accounts(sql):
    migrate(sql, FILES[0])
    sql(OLD_DATA)
    migrate(sql, FILES[1])
    sql("INSERT INTO medsim_en.audit_log (action) VALUES ('x')")
    for change in ("UPDATE medsim_en.audit_log SET action = 'y'", "DELETE FROM medsim_en.audit_log"):
        with pytest.raises(Refused, match="not allowed"):
            sql(f"SET ROLE service_role; {change}")
    token = ("INSERT INTO medsim_en.student_tokens (student_id, token_hash, expires_at) "
             "SELECT id, '{}', NOW() FROM medsim_en.students")
    sql(token.format(1))
    with pytest.raises(Refused, match="one_active"):
        sql(token.format(2))
    sql("UPDATE medsim_en.student_tokens SET revoked_at = NOW()")
    sql(token.format(2))
    with pytest.raises(Refused, match="check constraint"):
        sql("INSERT INTO medsim_en.sessions (token_hash, expires_at) VALUES ('x', NOW())")
    with pytest.raises(Refused, match="check constraint"):
        sql("UPDATE medsim_en.admins SET role = 'owner'")


# ── Phase 4 ──────────────────────────────────────────
def test_phase_4_keeps_cases_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:5])
    content = (ROOT / f"cases/{CASE_IDS[0]}.json").read_text(encoding="utf-8")
    insert = f"""INSERT INTO medsim_en.cases (slug) VALUES ('SLUG');
        INSERT INTO medsim_en.case_versions (case_id, version, content, content_sha256)
          SELECT id, 1, $case${content}$case$, 'x' FROM medsim_en.cases WHERE slug = 'SLUG';
        UPDATE medsim_en.case_versions SET status = 'published', published_at = NOW() WHERE status = 'draft';"""
    sql(insert.replace("SLUG", "a"))
    before = sql("SELECT id, status, content::text, content_sha256, published_at FROM medsim_en.case_versions")
    migrate(sql, FILES[5], FILES[5])
    assert sql("SELECT id, status, content::text, content_sha256, published_at FROM medsim_en.case_versions") == before
    title = json.loads(content)["en"]["case_title"]
    assert sql("SELECT title, rubric IS NULL, revision FROM medsim_en.case_versions") == [f"{title}|t|0"]
    sql(insert.replace("SLUG", "b"))  # the import tool of the previous version


CREATE = """SELECT medsim_en.create_case_draft({case}, NULL, 'new', {origin}, NULL, 'Title', 's', 't',
  '{{"b": 1, "a": 2}}', 'sha', '{{"criteria": []}}', NULL)"""
AS_BACKEND = "SET ROLE service_role; "


def test_life_of_a_version(sql, case):
    [first, case_id] = sql("SELECT id || ',' || case_id FROM medsim_en.case_versions")[0].split(",")
    make = CREATE.format(case=f"'{case_id}'", origin=f"'{first}'")
    [draft] = sql(AS_BACKEND + make)
    assert sql(f"SELECT version, status, content::text FROM medsim_en.case_versions WHERE id = '{draft}'") == ['2|draft|{"b": 1, "a": 2}']
    same = "SELECT count(*), count(DISTINCT source_path), count(DISTINCT data_base64) FROM medsim_en.case_assets"
    assert sql(same) == ["2|1|1"]
    with pytest.raises(Refused, match="already has a draft"):
        sql(AS_BACKEND + make)

    publish = AS_BACKEND + "SELECT medsim_en.publish_case_version('{}', {}, NULL, 'notes')"
    with pytest.raises(Refused, match="must be approved"):
        sql(publish.format(draft, 0))
    sql(f"UPDATE medsim_en.case_versions SET content_approved_at = NOW(), rubric_approved_at = NOW(), revision = 3 WHERE id = '{draft}'")
    with pytest.raises(Refused, match="has changed"):
        sql(publish.format(draft, 2))
    sql(publish.format(draft, 3))
    status = "SELECT version, status, change_notes FROM medsim_en.case_versions ORDER BY version"
    assert sql(status) == ["1|archived|", "2|published|notes"]
    for change in ("rubric = NULL", "change_notes = 'x'", "content = '{}'", "rubric_approved_at = NULL", "import_report = '{}'", "status = 'draft'"):
        with pytest.raises(Refused, match="cannot be changed"):
            sql(AS_BACKEND + f"UPDATE medsim_en.case_versions SET {change} WHERE id = '{draft}'")
    with pytest.raises(Refused, match="Only a draft"):
        sql(AS_BACKEND + f"SELECT medsim_en.discard_case_draft('{draft}')")

    sql(publish.format(first, 0))  # restored as it was, though it has no rubric
    assert sql(status) == ["1|published|", "2|archived|notes"]

    [other] = sql(AS_BACKEND + CREATE.format(case="NULL", origin="NULL"))
    assert sql("SELECT count(*) FROM medsim_en.cases") == ["2"]
    sql(AS_BACKEND + f"SELECT medsim_en.discard_case_draft('{other}')")
    assert sql("SELECT count(*) FROM medsim_en.cases") == ["1"]
    [third] = sql(AS_BACKEND + make)
    sql(AS_BACKEND + f"SELECT medsim_en.discard_case_draft('{third}')")
    assert sql("SELECT count(*) FROM medsim_en.case_versions") == ["2"]


def test_only_the_backend_may_call_the_functions(sql, case):
    for role in ("anon", "authenticated"):
        with pytest.raises(Refused, match="permission denied"):
            sql(f"SET ROLE {role}; " + CREATE.format(case="NULL", origin="NULL"))


# ── Phase 5 ──────────────────────────────────────────
def test_phase_5_keeps_attempts_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:6])
    sql(OLD_DATA + OLD_ATTEMPT + """INSERT INTO medsim_en.cases (slug) VALUES ('c');
        INSERT INTO medsim_en.case_versions (case_id, version, content, content_sha256) SELECT id, 1, '{}', 'x' FROM medsim_en.cases;""")
    submit = ATTEMPT.format("'{}'") + "UPDATE medsim_en.attempts SET status = 'submitted' WHERE status = 'in_progress';"
    sql(submit)  # its review never succeeded
    before = sql("SELECT id, status, blocks, evaluation FROM medsim_en.attempts ORDER BY id")
    migrate(sql, FILES[6], FILES[6])
    assert sql("SELECT id, status, blocks, evaluation FROM medsim_en.attempts ORDER BY id") == before
    assert sql("SELECT state, tries FROM medsim_en.grading_jobs") == ["pending|0"]  # the finished one needs none
    # The previous version goes on submitting and reviewing.
    sql(AS_BACKEND + submit + "UPDATE medsim_en.attempts SET status = 'completed', evaluation = '{}' WHERE status = 'submitted'")
    assert sql("SELECT count(*), count(DISTINCT attempt_id) FROM medsim_en.grading_jobs") == ["2|2"]


def test_a_job_comes_with_the_submitted_work_only(sql, case):
    sql(OLD_DATA + ATTEMPT.format("'{}'"))
    sql(AS_BACKEND + "UPDATE medsim_en.attempts SET answers = '{}'")
    assert sql("SELECT count(*) FROM medsim_en.grading_jobs") == ["0"]
    sql(AS_BACKEND + "UPDATE medsim_en.attempts SET status = 'submitted', voided_at = NOW()")
    assert sql("SELECT count(*) FROM medsim_en.grading_jobs") == ["0"]


def test_corrections_and_the_original_evaluation(sql, case):
    sql(OLD_DATA + ATTEMPT.format("'{}'") + "UPDATE medsim_en.attempts SET status = 'submitted'")
    revise = AS_BACKEND + """SELECT medsim_en.revise_grade(a.id, {}, s.id, '{{"total": 70}}', '{{"total": 85.2, "passed": true}}',
        '{{}}', '', 'reason') FROM medsim_en.attempts a, medsim_en.admins s"""
    with pytest.raises(Refused, match="has changed"):  # there is no grade yet
        sql(revise.format(1))
    sql(AS_BACKEND + "UPDATE medsim_en.attempts SET status = 'completed', evaluation = '{\"a\": 1}', score = 70, passed = false, published_at = NOW()")
    for change in ("evaluation = '{}'", "evaluation = NULL"):
        with pytest.raises(Refused, match="cannot be changed"):
            sql(AS_BACKEND + f"UPDATE medsim_en.attempts SET {change}")
    with pytest.raises(Refused, match="check constraint"):
        sql("UPDATE medsim_en.attempts SET score = 100.1")
    with pytest.raises(Refused, match="has changed"):
        sql(revise.format(2))
    sql(revise.format(1))
    assert sql("SELECT score, passed, published_at IS NULL FROM medsim_en.attempts") == ["85.2|t|t"]
    with pytest.raises(Refused, match="has changed"):  # two instructors at once
        sql(revise.format(1))
    for change in ("UPDATE medsim_en.grade_revisions SET reason = 'x'", "DELETE FROM medsim_en.grade_revisions"):
        with pytest.raises(Refused, match="not allowed"):
            sql(AS_BACKEND + change)
    sql("UPDATE medsim_en.attempts SET voided_at = NOW()")
    with pytest.raises(Refused, match="has changed"):
        sql(revise.format(2))


# ── Phase 6 ──────────────────────────────────────────
def test_phase_6_keeps_attempts_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:7])
    sql(OLD_DATA + OLD_ATTEMPT + """INSERT INTO medsim_en.cases (slug) VALUES ('c');
        INSERT INTO medsim_en.case_versions (case_id, version, content, content_sha256) SELECT id, 1, '{}', 'x' FROM medsim_en.cases;"""
        + ATTEMPT.format("'{}'"))
    before = sql("SELECT id, status, mode, blocks, evaluation, allocation FROM medsim_en.attempts ORDER BY id")
    migrate(sql, FILES[7], FILES[7])
    assert sql("SELECT id, status, mode, blocks, evaluation, allocation FROM medsim_en.attempts ORDER BY id") == before
    with pytest.raises(Refused, match="one_unfinished_practice"):  # still one unfinished practice of a case
        sql(AS_BACKEND + ATTEMPT.format("'{}'"))
    sql(AS_BACKEND + "UPDATE medsim_en.attempts SET status = 'submitted' WHERE status = 'in_progress'; " + ATTEMPT.format("'{}'"))


def test_copies_belong_to_the_family_of_their_original(sql, case):
    """Also those made before phase 6, which are known from the log only."""
    version = "(SELECT v.id FROM medsim_en.case_versions v JOIN medsim_en.cases c ON c.id = v.case_id WHERE c.slug = '{}')"
    families = "SELECT string_agg(slug, ',' ORDER BY slug) FROM medsim_en.cases GROUP BY family_id ORDER BY 1"
    sql(AS_BACKEND + CREATE.format(case="NULL", origin=version.format("c")))
    assert sql(families) == ["c,new"]
    sql("UPDATE medsim_en.cases SET family_id = gen_random_uuid()")
    for slug in ("copy", "word-file"):
        sql(AS_BACKEND + CREATE.format(case="NULL", origin="NULL").replace("'new'", f"'{slug}'"))
    assert len(sql(families)) == 4
    for slug, copied in (("new", version.format("c")), ("copy", version.format("new")), ("word-file", "NULL")):
        sql(f"""INSERT INTO medsim_en.audit_log (action, details)
            VALUES ('case_draft_created', jsonb_build_object('case', '{slug}', 'copied_from', {copied}))""")
    migrate(sql, FILES[7], FILES[7])
    assert sql(families) == ["c,copy,new", "word-file"]


@pytest.fixture
def exam(sql, case):
    """A student, an instructor and a function that saves an exam as the backend does."""
    sql(OLD_DATA + f"INSERT INTO medsim_en.students (organization_id, login) VALUES ({ORG}, 'STU-002')")
    [version] = sql("SELECT id FROM medsim_en.case_versions")
    [one, two] = sql("SELECT id FROM medsim_en.students ORDER BY login")

    def save(exam_id=None, revision=0, cases=((version, "easy"),), students=(one,), **changes):
        values = {"title": "T", "instructions": "", "opens_at": "2027-02-12T05:00:00+00:00", "closes_at": "2027-02-12T08:00:00+00:00",
                  "timezone": "Asia/Tashkent", "case_order": "fixed", "attempt_limit": 1, "locks_practice": True, **changes}
        listed = [{"case_version_id": v, "difficulty": d, "difficulty_version": 1} for v, d in cases]
        return sql(AS_BACKEND + f"""SELECT medsim_en.save_exam({f"'{exam_id}'" if exam_id else 'NULL'}, {revision}, {ORG},
            (SELECT id FROM medsim_en.admins), '{json.dumps(values)}', '{json.dumps(listed)}', '{json.dumps(list(students))}')""")[0]
    save.version, save.one, save.two = version, one, two
    return save


RUN = """INSERT INTO medsim_en.exam_runs (session_id, student_id, number, case_order)
  SELECT '{0}', '{1}', {2}, jsonb_agg(id) FROM medsim_en.exam_cases WHERE session_id = '{0}'"""
EXAM_ATTEMPT = """INSERT INTO medsim_en.attempts (student_id, case_version_id, status, allocation, mode, exam_run_id, exam_case_id)
  SELECT r.student_id, c.case_version_id, 'in_progress', '{}', 'exam', r.id, c.id
  FROM medsim_en.exam_runs r JOIN medsim_en.exam_cases c USING (session_id)"""


def test_saving_an_exam(sql, exam):
    exam_id = exam()
    pinned = "SELECT id, position, difficulty FROM medsim_en.exam_cases"
    before = sql(pinned)
    exam(exam_id, 0, students=(exam.one, exam.two), title="New")
    assert sql(pinned) == before  # the same cases keep their IDs
    assert sql("SELECT title, revision, status FROM medsim_en.exam_sessions") == ["New|1|draft"]
    with pytest.raises(Refused, match="has changed"):
        exam(exam_id, 0)
    with pytest.raises(Refused, match="has changed"):  # a draft cannot be begun
        sql(AS_BACKEND + RUN.format(exam_id, exam.one, 1))
    exam(exam_id, 1, cases=((exam.version, "advanced"),), students=(exam.one, exam.two))
    assert sql("SELECT difficulty FROM medsim_en.exam_cases") == ["advanced"]
    with pytest.raises(Refused, match="check constraint"):
        exam(closes_at="2027-02-12T05:00:00+00:00")

    sql("UPDATE medsim_en.exam_sessions SET status = 'assigned'")
    with pytest.raises(Refused, match="has changed"):  # drawn from cases the exam no longer has
        sql(AS_BACKEND + f"INSERT INTO medsim_en.exam_runs (session_id, student_id, number, case_order) VALUES ('{exam_id}', '{exam.one}', 1, '[\"x\"]')")
    sql(AS_BACKEND + RUN.format(exam_id, exam.one, 1))
    now = {"cases": ((exam.version, "advanced"),), "students": (exam.one, exam.two)}
    for change in ({"cases": ((exam.version, "easy"),)}, {"attempt_limit": 2}, {"case_order": "random"}, {"opens_at": "2027-02-12T04:00:00+00:00"}):
        with pytest.raises(Refused, match="has begun"):
            exam(exam_id, 2, **{**now, **change})
    with pytest.raises(Refused, match="foreign key"):
        exam(exam_id, 2, **{**now, "students": (exam.two,)})
    exam(exam_id, 2, **{**now, "students": (exam.one,)}, closes_at="2027-02-12T09:00:00+00:00")
    assert sql("SELECT count(*) FROM medsim_en.exam_participants") == ["1"]


def test_attempts_at_an_exam(sql, exam):
    exam_id = exam()
    sql("UPDATE medsim_en.exam_sessions SET status = 'assigned'")
    sql(AS_BACKEND + ATTEMPT.replace("s.id, s.organization_id", f"'{exam.one}', s.organization_id").replace(
        "medsim_en.case_versions v;", "medsim_en.case_versions v LIMIT 1;").format("'{}'"))  # an unfinished practice of the case
    sql(AS_BACKEND + RUN.format(exam_id, exam.one, 1))
    with pytest.raises(Refused, match="duplicate key"):
        sql(AS_BACKEND + RUN.format(exam_id, exam.one, 1))
    sql(AS_BACKEND + EXAM_ATTEMPT)
    with pytest.raises(Refused, match="one_running_in_exam|one_per_exam_case"):
        sql(AS_BACKEND + EXAM_ATTEMPT)
    of_exam = "WHERE mode = 'exam'"
    sql(AS_BACKEND + f"UPDATE medsim_en.attempts SET status = 'submitted' {of_exam}")
    with pytest.raises(Refused, match="one_per_exam_case"):
        sql(AS_BACKEND + EXAM_ATTEMPT)
    for change in ("mode = 'practice'", "exam_run_id = NULL", "mode = 'practice', exam_run_id = NULL, exam_case_id = NULL"):
        with pytest.raises(Refused, match="into or out of an exam|check constraint"):
            sql(AS_BACKEND + f"UPDATE medsim_en.attempts SET {change} {of_exam}")
    with pytest.raises(Refused, match="check constraint"):
        sql(AS_BACKEND + f"INSERT INTO medsim_en.attempts (student_id, mode) VALUES ('{exam.one}', 'exam')")
    for change in ("UPDATE medsim_en.exam_runs SET number = 2", "DELETE FROM medsim_en.exam_runs"):
        with pytest.raises(Refused, match="not allowed"):
            sql(AS_BACKEND + change)
    with pytest.raises(Refused, match="foreign key|not allowed"):
        sql(AS_BACKEND + "DELETE FROM medsim_en.exam_sessions")
    sql(AS_BACKEND + f"UPDATE medsim_en.attempts SET voided_at = NOW() {of_exam}")
    sql(AS_BACKEND + EXAM_ATTEMPT)  # annulled: the case can be taken again


def test_importing_students(sql, exam):
    def load(rows, only_new="false", org=ORG):
        rows = json.dumps([{"login": l, "group": g} for l, g in rows])
        return sql(AS_BACKEND + f"SELECT medsim_en.import_students({org}, '{rows}', {only_new})")
    rows = [("STU-001", "A"), ("STU-010", "A"), ("STU-010", "B"), ("STU-011", None)]
    before = sql("SELECT * FROM medsim_en.students WHERE login = 'STU-001'")
    assert load(rows) == ["2"] and load(rows) == ["0"]
    assert sql("SELECT * FROM medsim_en.students WHERE login = 'STU-001'") == before
    assert sql("SELECT g.name, count(*) FROM medsim_en.groups g JOIN medsim_en.group_members m ON m.group_id = g.id GROUP BY 1 ORDER BY 1") == ["A|2", "B|1"]
    with pytest.raises(Refused, match="are taken"):
        load([("STU-010", "C"), ("STU-012", "C")], "true")
    sql("INSERT INTO medsim_en.organizations (name, slug) VALUES ('Other', 'other')")
    with pytest.raises(Refused, match="are taken"):
        load([("STU-010", "D"), ("STU-013", "D")], org="(SELECT id FROM medsim_en.organizations WHERE slug = 'other')")
    assert sql("SELECT count(*) FROM medsim_en.students WHERE login IN ('STU-012', 'STU-013')") == ["0"]  # all or nothing
    assert sql("SELECT count(*) FROM medsim_en.groups") == ["2"]


def test_only_the_backend_may_use_groups_and_exams(sql, case):
    calls = ["SELECT medsim_en.import_students(NULL, '[]', false)", "SELECT medsim_en.save_exam(NULL, 0, NULL, NULL, '{}', '[]', '[]')"]
    calls += [f"SELECT * FROM medsim_en.{t}" for t in ("groups", "group_members", "practice_access", "exam_sessions", "exam_cases",
                                                       "exam_participants", "exam_runs")]
    for role in ("anon", "authenticated"):
        for call in calls:
            with pytest.raises(Refused, match="permission denied"):
                sql(f"SET ROLE {role}; {call}")
    assert sql("SELECT count(*) FROM pg_class WHERE relnamespace = 'medsim_en'::regnamespace AND relkind = 'r' AND NOT relrowsecurity") == ["0"]


def test_system_pages_keep_accounts_and_the_previous_version_working(sql):
    migrate(sql, *FILES[:8])
    sql(OLD_DATA)
    before = sql("SELECT id, login, password_hash, role, is_active FROM medsim_en.admins")
    migrate(sql, FILES[8], FILES[8])
    assert sql("SELECT id, login, password_hash, role, is_active FROM medsim_en.admins") == before
    assert sql("SELECT must_change_password FROM medsim_en.admins") == ["f"]
    sql(f"INSERT INTO medsim_en.admins (organization_id, login, password_hash, password_salt) VALUES ({ORG}, 'ADM-02', 'h', 's')")

    sql("SET ROLE service_role; INSERT INTO medsim_en.system_settings (admin_id, settings) "
        "SELECT id, '{\"student_token_days\": 30}' FROM medsim_en.admins WHERE login = 'ADM-01'")
    for change in ("UPDATE medsim_en.system_settings SET settings = '{}'", "DELETE FROM medsim_en.system_settings"):
        with pytest.raises(Refused, match="not allowed"):
            sql(change)
    for role in ("anon", "authenticated"):
        with pytest.raises(Refused, match="permission denied"):
            sql(f"SET ROLE {role}; SELECT * FROM medsim_en.system_settings")


def test_a_backup_copy_can_be_put_back(sql, case):
    """docs/restore-backup.sql"""
    sql(OLD_DATA + ATTEMPT.format("'{}'"))
    sql("UPDATE medsim_en.attempts SET status = 'submitted', stage = NULL")
    sql("INSERT INTO medsim_en.audit_log (action) VALUES ('one'), ('two')")
    tables = sql("SELECT tablename FROM pg_tables WHERE schemaname = 'medsim_en' ORDER BY 1")
    sql("CREATE SCHEMA copy; " + "".join(f"CREATE TABLE copy.{t} AS TABLE medsim_en.{t};" for t in tables))

    def rows():
        return {t: sql(f"SELECT t::text FROM medsim_en.{t} t ORDER BY 1") for t in tables}
    before = rows()
    assert before["attempts"] and before["grading_jobs"] and before["case_assets"]
    restore = (ROOT / "docs" / "restore-backup.sql").read_text(encoding="utf-8").replace("MEDSIM_BACKUP", "copy")

    sql("TRUNCATE medsim_en.attempts CASCADE; UPDATE medsim_en.students SET password_hash = 'x';"
        "INSERT INTO medsim_en.feedback (message) VALUES ('later')")
    damaged = rows()
    sql("CREATE TABLE copy.kept AS TABLE copy.students; DELETE FROM copy.students")
    with pytest.raises(Refused, match="rows of .* break"):
        sql(restore)
    assert rows() == damaged

    sql("INSERT INTO copy.students SELECT * FROM copy.kept; DROP TABLE copy.kept")
    sql(restore)
    assert rows() == before
    sql("INSERT INTO medsim_en.audit_log (action) VALUES ('three')")  # the counter goes on after the last number
    with pytest.raises(Refused, match="cannot be changed"):
        sql("UPDATE medsim_en.attempts SET diagnosis = 'x'")
