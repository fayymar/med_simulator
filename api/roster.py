"""Anonymous IDs and groups of students. Nothing here takes names or other personal data."""
import csv
import io
import re

from fastapi import APIRouter, HTTPException, Request

from . import auth, db
from .staff import scope, scoped
from .web import as_text, as_uuid, limiter, read_json

router = APIRouter(prefix="/api/admin")

# Short codes such as "Group 12" or "2027-A": there is no room for a list of names.
GROUP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,39}")
PREFIX = re.compile(r"[A-Z]{2,5}")
COLUMNS = {"student_id", "group"}
MAX_ROWS = 2000
MAX_NEW_IDS = 200


def organization_of(staff: dict) -> str:
    """Where new groups, IDs and exams belong. A super admin makes them in the organisation of their own account."""
    if not staff["organization_id"]:
        raise HTTPException(403, "This account has no organisation")
    return staff["organization_id"]


def group_name(raw) -> str:
    name = " ".join(as_text(raw, "name", 200).split())
    if not GROUP_NAME.fullmatch(name):
        raise HTTPException(400, "A group name has up to 40 Latin letters, digits, spaces and . _ / -")
    return name


async def students_in(organization_id: str, ids, name: str = "student") -> list:
    """These IDs without repeats, all of them students of the organisation."""
    if not isinstance(ids, list) or len(ids) > MAX_ROWS:
        raise HTTPException(400, "Invalid list of students")
    ids = list(dict.fromkeys(as_uuid(i, name) for i in ids))
    if len(await db.select_in("students", "id", ids, "id", organization_id=db.eq(organization_id))) != len(ids):
        raise HTTPException(404, "Student not found")
    return ids


# ── Groups ───────────────────────────────────────────
@router.get("/groups")
async def groups(request: Request):
    staff = await auth.require_staff(request)
    rows = await db.select("groups", "id,name,organization_id", order="name", **scope(staff))
    members = {}
    for m in await db.select_in("group_members", "group_id", [g["id"] for g in rows]):
        members.setdefault(m["group_id"], []).append(m["student_id"])
    return [{"id": g["id"], "name": g["name"], "student_ids": members.get(g["id"], [])} for g in rows]


@router.post("/groups")
async def create_group(request: Request):
    staff = await auth.require_staff(request)
    organization_id, name = organization_of(staff), group_name((await read_json(request)).get("name"))
    if await db.select_one("groups", "id", organization_id=db.eq(organization_id), name=db.eq(name)):
        raise HTTPException(409, "There is already a group with this name")
    await auth.audit(staff, "group_created", organization_id, group=name)
    [group] = await db.insert("groups", {"organization_id": organization_id, "name": name})
    return {"id": group["id"]}


@router.post("/groups/{group_id}/members")
async def change_members(group_id: str, request: Request):
    """`{add: [student IDs], remove: [student IDs]}`"""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    group = await scoped(staff, "groups", group_id, "group")
    add = await students_in(group["organization_id"], data.get("add") or [])
    remove = await students_in(group["organization_id"], data.get("remove") or [])
    await auth.audit(staff, "group_members_changed", group["organization_id"], group=group["name"], added=add, removed=remove)
    if add:
        await db.insert("group_members", [{"group_id": group["id"], "student_id": s} for s in add],
                        ignore_duplicates_on="group_id,student_id")
    for i in range(0, len(remove), 100):
        await db.delete("group_members", group_id=db.eq(group["id"]), student_id=db.is_in(remove[i:i + 100]))
    return {"ok": True}


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, request: Request):
    """The students, their attempts and exams stay."""
    staff = await auth.require_staff(request)
    group = await scoped(staff, "groups", group_id, "group")
    rules = await db.select("practice_access", "group_ids", organization_id=db.eq(group["organization_id"]), access="eq.selected")
    if any(group["id"] in r["group_ids"] for r in rules):
        raise HTTPException(409, "Practice cases are open to this group. Change that first.")
    await auth.audit(staff, "group_deleted", group["organization_id"], group=group["name"])
    await db.delete("groups", id=db.eq(group["id"]))
    return {"ok": True}


# ── New IDs ──────────────────────────────────────────
def read_csv(text: str) -> list:
    """[{line, student_id, group, error}] of a file with the columns student_id and, if wanted, group."""
    text = text.lstrip("\ufeff")
    first = text.split("\n", 1)[0]
    try:  # Excel writes ; or tabs in many countries
        rows = list(csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count), strict=True))
    except csv.Error:
        raise HTTPException(400, "This is not a readable CSV file")
    header = [c.strip().lower() for c in rows[0]] if rows else []
    if "student_id" not in header or not set(header) <= COLUMNS or len(set(header)) != len(header):
        raise HTTPException(400, "The first line must be: student_id,group. No other columns are accepted: "
                                 "the file must not contain names or contacts.")
    result, seen = [], set()
    for line, cells in enumerate(rows[1:], 2):
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        values = dict(zip(header, cells))
        login, group = auth.normalize_login(values.get("student_id")), " ".join(values.get("group", "").split()) or None
        error = None
        if len(cells) > len(header) and any(cells[len(header):]):
            error = "Too many columns"
        elif not auth.LOGIN_REGEX.fullmatch(login):
            error = "The ID must look like STU-001"
        elif group and not GROUP_NAME.fullmatch(group):
            error = "The group may have up to 40 Latin letters, digits, spaces and . _ / -"
        elif (login, group) in seen:
            error = "This line repeats an earlier one"
        seen.add((login, group))
        # What does not look like an ID or a group may be a name: it is not sent back or kept.
        result.append({"line": line, "student_id": login if auth.LOGIN_REGEX.fullmatch(login) else "",
                       "group": group if group and GROUP_NAME.fullmatch(group) else None, "error": error})
    if not result:
        raise HTTPException(400, "The file has no students")
    if len(result) > MAX_ROWS:
        raise HTTPException(400, f"At most {MAX_ROWS} lines at once")
    return result


async def import_rows(staff: dict, organization_id: str, rows: list, only_new: bool) -> int:
    await auth.audit(staff, "students_imported", organization_id, students=sorted({r["login"] for r in rows}),
                     groups=sorted({r["group"] for r in rows if r["group"]}))
    return await db.call("import_students", p_organization=organization_id, p_rows=rows, p_only_new=only_new)


@router.post("/students/import")
@limiter.limit("30/minute")
async def import_students(request: Request):
    """`{csv, commit}`. Without `commit` only shows what would happen. With an error in any line nothing is saved.

    It only adds: nobody is removed from a group, and nobody's access or attempts change.
    """
    staff = await auth.require_staff(request)
    data = await read_json(request)
    organization_id = organization_of(staff)
    rows = read_csv(as_text(data.get("csv"), "file", 200_000))
    accounts = {s["login"]: s for s in await db.select_all("students", "id,login,organization_id")}
    names = {g["id"]: g["name"] for g in await db.select_all("groups", organization_id=db.eq(organization_id))}
    members = {(m["student_id"], names[m["group_id"]]) for m in await db.select_in("group_members", "group_id", names)}
    for row in rows:
        account = accounts.get(row["student_id"])
        if account and account["organization_id"] != organization_id:
            row["error"] = row["error"] or "This ID is taken"
        row["new_student"] = not account
        row["new_group"] = bool(row["group"]) and row["group"] not in names.values()
        row["changes"] = not row["error"] and bool(not account or row["group"] and (account["id"], row["group"]) not in members)
    errors = sum(bool(r["error"]) for r in rows)
    summary = {"rows": rows, "errors": errors, "new_students": len({r["student_id"] for r in rows if r["new_student"] and not r["error"]}),
               "new_groups": sorted({r["group"] for r in rows if r["new_group"] and not r["error"]}), "saved": False}
    if data.get("commit") is True:
        if errors:
            raise HTTPException(400, "Correct the lines with errors first. Nothing has been saved.")
        await import_rows(staff, organization_id, [{"login": r["student_id"], "group": r["group"]} for r in rows], False)
        summary["saved"] = True
    return summary


@router.post("/students/create")
@limiter.limit("30/minute")
async def create_students(request: Request):
    """`{count, prefix, group}`: makes the next free IDs, such as STU-101, STU-102."""
    staff = await auth.require_staff(request)
    data = await read_json(request)
    organization_id, count = organization_of(staff), data.get("count")
    prefix = as_text(data.get("prefix") or "STU", "prefix", 10).strip().upper()
    group = group_name(data["group"]) if data.get("group") else None
    if type(count) is not int or not 1 <= count <= MAX_NEW_IDS:
        raise HTTPException(400, f"Choose from 1 to {MAX_NEW_IDS} IDs")
    if not PREFIX.fullmatch(prefix) or prefix == "ADM":
        raise HTTPException(400, "The beginning of the ID is 2 to 5 Latin letters, not ADM")
    used = [int(s["login"].split("-")[1]) for s in await db.select_all("students", "login") if s["login"].startswith(f"{prefix}-")]
    first = max(used, default=0) + 1
    if first + count - 1 > 99999:
        raise HTTPException(400, "There are no free numbers left. Choose another beginning.")
    logins = [f"{prefix}-{n:03d}" for n in range(first, first + count)]
    await import_rows(staff, organization_id, [{"login": l, "group": group} for l in logins], True)
    return {"students": logins}
