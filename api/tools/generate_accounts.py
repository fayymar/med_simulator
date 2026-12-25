"""Generate sign-in IDs and passwords for the English version.

Usage:
    python api/tools/generate_accounts.py --students 100 --admins 10 --out /path/to/dir

Writes two files to --out (keep them out of the repository):
    accounts.csv  - role, login, password (hand these out)
    accounts.sql  - INSERT statements with password hashes for medsim_en

Hashing matches api/auth.py: PBKDF2-HMAC-SHA256, 100 000 iterations, hex salt.
Existing logins are skipped (ON CONFLICT DO NOTHING), so numbering can be
continued with --start-student / --start-admin.
"""
import argparse
import csv
import hashlib
import os
import secrets

# No look-alike characters (0/O, 1/l/I) so passwords are easy to read out.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def make_password(n=10):
    raw = "".join(secrets.choice(ALPHABET) for _ in range(n))
    return f"{raw[:5]}-{raw[5:]}"


def hash_password(password):
    salt = secrets.token_hex(16)
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex(), salt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--students", type=int, default=100)
    ap.add_argument("--admins", type=int, default=10)
    ap.add_argument("--start-student", type=int, default=1)
    ap.add_argument("--start-admin", type=int, default=1)
    ap.add_argument("--schema", default="medsim_en")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    rows, sql = [], []
    org = f"(SELECT id FROM {a.schema}.organizations WHERE slug = 'default')"
    for role, prefix, width, start, count, table in [
        ("student", "STU", 3, a.start_student, a.students, "students"),
        ("admin", "ADM", 2, a.start_admin, a.admins, "admins"),
    ]:
        for i in range(start, start + count):
            login = f"{prefix}-{i:0{width}d}"
            pw = make_password()
            h, salt = hash_password(pw)
            rows.append((role, login, pw))
            sql.append(
                f"INSERT INTO {a.schema}.{table} (organization_id, login, password_hash, password_salt) "
                f"VALUES ({org}, '{login}', '{h}', '{salt}') ON CONFLICT (login) DO NOTHING;"
            )

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "accounts.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["role", "login", "password"])
        w.writerows(rows)
    with open(os.path.join(a.out, "accounts.sql"), "w") as f:
        f.write("\n".join(sql) + "\n")
    print(f"{len(rows)} accounts written to {a.out}")


if __name__ == "__main__":
    main()
