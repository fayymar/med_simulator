"""The case editor: drafts, images, rubrics, Word files, publishing.

Everybody on the staff sees the shared cases (those of no organisation) and may copy them; only a super admin
changes them. An instructor changes the cases of their own organisation.
"""
import asyncio
import base64
import hashlib
import json
import re
import secrets
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from . import ai, auth, authoring, cases, catalogue, db, importer, word
from .web import Throttle, as_text, as_uuid, read_body, read_json

router = APIRouter(prefix="/api/admin")

MAX_DRAFT_BYTES = 2 * 1024 * 1024
MAX_IMAGES = 60
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
WORD_TEMPLATE = Path(__file__).parent / "case_template.docx"

ai_throttle = Throttle(limit=20, seconds=3600)      # per member of staff
# Files are unpacked one at a time: the server has little memory, and students are using it.
unpacking = asyncio.Lock()
upload_throttle = Throttle(limit=100, seconds=3600)


# ── Finding a version ────────────────────────────────
def visible(staff: dict, case: dict) -> bool:
    return case["organization_id"] is None or auth.may_access(staff, case["organization_id"])


async def find(request: Request, version_id: str, to_change: bool = False) -> tuple:
    """(staff, case, version) if this person may see the case, or change it when `to_change`."""
    staff = await auth.require_staff(request)
    version = await db.select_one("case_versions", id=db.eq(as_uuid(version_id, "version")))
    case = version and await db.select_one("cases", id=db.eq(version["case_id"]))
    if not case or not visible(staff, case):
        raise HTTPException(404, "Case not found")
    if to_change and not auth.may_access(staff, case["organization_id"]):
        raise HTTPException(403, "This case is shared by all organisations. Make a copy to change it.")
    version["assets"] = {a["source_path"]: a["id"] for a in await db.select(
        "case_assets", "id,source_path", case_version_id=db.eq(version["id"]), order="source_path")}
    return staff, case, version


async def find_draft(request: Request, version_id: str) -> tuple:
    staff, case, version = await find(request, version_id, to_change=True)
    if version["status"] != "draft":
        raise HTTPException(409, "Only a draft can be changed. Start a new version first.")
    return staff, case, version


def same_revision(version: dict, data: dict):
    if data.get("revision") != version["revision"]:
        raise HTTPException(409, "This draft was changed in another window or by a colleague. Reload the page to see it.")


async def store(staff: dict, version: dict, **values) -> dict:
    """Changes a draft, unless somebody else has changed or published it meanwhile."""
    values = {**values, "revision": version["revision"] + 1, "updated_at": auth.now().isoformat(), "updated_by": staff["id"]}
    if not await db.update("case_versions", values, id=db.eq(version["id"]), status="eq.draft",
                           revision=db.eq(version["revision"])):
        same_revision(version, {})
    return {**version, **values}


def digest(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()


async def logins(ids) -> dict:
    ids = {i for i in ids if i}
    return {a["id"]: a["login"] for a in await db.select("admins", "id,login", id=db.is_in(ids))} if ids else {}


def approval(version: dict, part: str, names: dict):
    at = version[f"{part}_approved_at"]
    return at and {"at": at, "by": names.get(version[f"{part}_approved_by"])}


async def shown(staff: dict, case: dict, version: dict) -> dict:
    """A version as the editor sees it."""
    names = await logins(version[c] for c in ("content_approved_by", "rubric_approved_by", "published_by"))
    content = version["content"]
    return {
        **{k: version[k] for k in ("id", "case_id", "version", "status", "revision", "specialty", "teaser", "change_notes",
                                   "published_at", "import_report")},
        "source": content.get("source") or "", "content": content["en"], "rubric": version["rubric"],
        "published_by": names.get(version["published_by"]), "shared": case["organization_id"] is None,
        "may_change": auth.may_access(staff, case["organization_id"]),
        "content_approved": approval(version, "content", names), "rubric_approved": approval(version, "rubric", names),
        "images": [{"id": i, "src": s} for s, i in version["assets"].items()], "problems": authoring.check(version),
        "tasks": cases.tasks({**content["en"], "assets": version["assets"]}, {}, []),
    }


# ── The list ─────────────────────────────────────────
@router.get("/cases")
async def list_cases(request: Request):
    staff = await auth.require_staff(request)
    rows = [c for c in await db.select("cases", "id,organization_id,is_active", order="sort_order") if visible(staff, c)]
    versions = await db.select("case_versions", "id,case_id,version,status,title,specialty,change_notes,created_at,updated_at,"
                               "published_at,published_by", order="version.desc")
    names = await logins(v["published_by"] for v in versions)
    by_case = {}
    for v in versions:
        by_case.setdefault(v["case_id"], []).append({**{k: v[k] for k in v if k not in ("case_id", "published_by")},
                                                     "published_by": names.get(v["published_by"])})
    return [{"id": c["id"], "shared": c["organization_id"] is None, "may_change": auth.may_access(staff, c["organization_id"]),
             "versions": by_case[c["id"]]} for c in rows if c["id"] in by_case]


@router.get("/case-editor")
async def editor_data(request: Request):
    """What the editor needs once: the catalogue, the stages and the common rules of the levels."""
    await auth.require_staff(request)
    return {"catalogue": catalogue.CATALOGUE, "default_minutes": cases.DEFAULT_MINUTES, "total_minutes": cases.TOTAL_MINUTES,
            "stages": [{"id": s, "name": n, "conclusions": cases.CONCLUSIONS[s]} for s, n in authoring.STAGE_NAMES.items()],
            "max_tasks": authoring.TASKS_MAX,
            "levels": [{"id": key, **{k: rules[k] for k in ("name", "description", "hints", "required_depth",
                                                         "partial_credit_policy", "without_reasons")}}
                       for key, rules in cases.DIFFICULTY[cases.DIFFICULTY_VERSION].items()]}


# ── Drafts ───────────────────────────────────────────
async def create_draft(staff: dict, content: dict, *, source="", specialty="", teaser="", rubric=None, report=None,
                       case: dict = None, copy_images_of: str = None) -> str:
    """A new draft: of `case`, or of a new case that belongs to the author's organisation."""
    slug = f"{re.sub(r'[^a-z0-9]+', '-', content['case_title'].lower()).strip('-')[:50] or 'case'}-{secrets.token_hex(4)}"
    organization_id = case["organization_id"] if case else staff["organization_id"]
    if not case and not organization_id and staff["role"] != auth.SUPER_ADMIN:
        raise HTTPException(403, "This account has no organisation")
    whole = {"id": case["slug"] if case else slug, "source": source, "en": content}
    await auth.audit(staff, "case_draft_created", organization_id, case=whole["id"], copied_from=copy_images_of)
    return await db.call(
        "create_case_draft", p_case_id=case and case["id"], p_organization_id=organization_id, p_slug=slug,
        p_from=copy_images_of, p_admin=staff["id"], p_title=content["case_title"], p_specialty=specialty, p_teaser=teaser,
        p_content=whole, p_sha256=digest(whole), p_rubric=rubric or authoring.blank_rubric(), p_report=report)


def title_of(value) -> str:
    title = as_text(value, "title", 200).strip()
    if not title:
        raise HTTPException(400, "Write a title")
    return title


@router.post("/cases")
async def new_case(request: Request):
    staff = await auth.require_staff(request)
    title = title_of((await read_json(request)).get("title"))
    return {"id": await create_draft(staff, authoring.blank_content(title))}


@router.post("/case-versions/{version_id}/draft")
async def new_version(version_id: str, request: Request):
    """Starts the next version of a case from this one. If the case already has a draft, returns that one."""
    staff, case, version = await find(request, version_id, to_change=True)
    if draft := await db.select_one("case_versions", "id", case_id=db.eq(case["id"]), status="eq.draft"):
        return {"id": draft["id"], "existing": True}
    return {"id": await create_draft(staff, version["content"]["en"], source=version["content"].get("source") or "",
                                     specialty=version["specialty"], teaser=version["teaser"], rubric=version["rubric"],
                                     case=case, copy_images_of=version["id"]), "existing": False}


@router.post("/case-versions/{version_id}/copy")
async def copy(version_id: str, request: Request):
    """A new case with the same content, in the author's own organisation."""
    staff, _, version = await find(request, version_id)
    content = {**version["content"]["en"], "case_title": f"Copy of {version['content']['en']['case_title']}"[:authoring.LINE_MAX]}
    return {"id": await create_draft(staff, content, source=version["content"].get("source") or "",
                                     specialty=version["specialty"], teaser=version["teaser"], rubric=version["rubric"],
                                     # Notes on a Word file that nobody has gone through yet must not get lost.
                                     report=version["import_report"] if version["status"] == "draft" else None,
                                     copy_images_of=version["id"])}


@router.get("/case-versions/{version_id}")
async def open_version(version_id: str, request: Request):
    return await shown(*await find(request, version_id))


@router.put("/case-versions/{version_id}")
async def save(version_id: str, request: Request):
    """`{revision, content, source, specialty, teaser, rubric, resolved: [note IDs]}`: the whole draft.

    A change of the content withdraws both approvals, a change of the rubric withdraws its own.
    """
    staff, case, version = await find_draft(request, version_id)
    data = await read_json(request, MAX_DRAFT_BYTES)
    same_revision(version, data)
    try:
        content = {"id": case["slug"], "source": authoring.text(data.get("source"), "Source"),
                   "en": authoring.clean_content(data.get("content"), version["assets"])}
        rubric = authoring.clean_rubric(data.get("rubric"), version["assets"])
        values = {"specialty": authoring.text(data.get("specialty"), "Specialty", authoring.LINE_MAX),
                  "teaser": authoring.text(data.get("teaser"), "Description", authoring.LINE_MAX)}
    except authoring.Invalid as e:
        raise HTTPException(400, str(e))
    values.update(content=content, content_sha256=digest(content), title=content["en"]["case_title"], rubric=rubric)
    if report := version["import_report"]:
        resolved = data.get("resolved")
        if not isinstance(resolved, list):
            raise HTTPException(400, "Invalid request")
        values["import_report"] = {**report, "flags": [{**f, "resolved": f["id"] in resolved} for f in report["flags"]]}
    # Compared as text: the order of results matters.
    changed = {k for k, v in values.items() if json.dumps(v) != json.dumps(version[k])} - {"content_sha256", "title"}
    if not changed:
        return await shown(staff, case, version)
    if changed - {"rubric"}:
        values.update(content_approved_at=None, content_approved_by=None)
    values.update(rubric_approved_at=None, rubric_approved_by=None)
    return await shown(staff, case, await store(staff, version, **values))


@router.post("/case-versions/{version_id}/discard")
async def discard(version_id: str, request: Request):
    staff, case, version = await find_draft(request, version_id)
    same_revision(version, await read_json(request))
    await auth.audit(staff, "case_draft_discarded", case["organization_id"], case=case["slug"], version=version["version"])
    await db.call("discard_case_draft", p_version=version["id"])
    return {"ok": True}


@router.get("/case-versions/{version_id}/preview/{level}")
async def preview(version_id: str, level: str, request: Request):
    _, _, version = await find(request, version_id)
    if level not in cases.DIFFICULTY[cases.DIFFICULTY_VERSION]:
        raise HTTPException(404, "Unknown level")
    return authoring.preview(version, level)


# ── Approval and publication ─────────────────────────
@router.post("/case-versions/{version_id}/approve")
async def approve(version_id: str, request: Request):
    """`{revision, part: content | rubric}`: this person confirms that part of the draft as it is now."""
    staff, case, version = await find_draft(request, version_id)
    data = await read_json(request)
    same_revision(version, data)
    part = data.get("part")
    if part not in ("content", "rubric"):
        raise HTTPException(400, "Invalid request")
    if found := authoring.errors(authoring.check(version), rubric=part == "rubric"):
        raise HTTPException(409, f"Not ready yet: {found[0]}")
    await auth.audit(staff, f"case_{part}_approved", case["organization_id"], case=case["slug"], version=version["version"],
                     revision=version["revision"])
    version = await store(staff, version, **{f"{part}_approved_at": auth.now().isoformat(), f"{part}_approved_by": staff["id"]})
    return await shown(staff, case, version)


@router.post("/case-versions/{version_id}/publish")
async def publish(version_id: str, request: Request):
    """Opens an approved draft to students. The version open until now is archived; attempts begun with it go on."""
    staff, case, version = await find_draft(request, version_id)
    data = await read_json(request)
    same_revision(version, data)
    notes = as_text(data.get("notes"), "note", 2000).strip()
    if not notes:
        raise HTTPException(400, "Write what is new in this version")
    if any(p["level"] == "error" for p in authoring.check(version)):
        raise HTTPException(409, "There are still problems to solve")
    if not version["content_approved_at"] or not version["rubric_approved_at"]:
        raise HTTPException(409, "The content and the rubric must be approved first")
    await auth.audit(staff, "case_published", case["organization_id"], case=case["slug"], version=version["version"], notes=notes)
    await db.call("publish_case_version", p_version=version["id"], p_revision=version["revision"], p_admin=staff["id"],
                  p_notes=notes)
    return {"ok": True}


@router.post("/case-versions/{version_id}/archive")
async def archive(version_id: str, request: Request):
    """Students can no longer start the case. Attempts already begun go on."""
    staff, case, version = await find(request, version_id, to_change=True)
    if version["status"] != "published":
        raise HTTPException(409, "Only a published version can be archived")
    await auth.audit(staff, "case_archived", case["organization_id"], case=case["slug"], version=version["version"])
    await db.update("case_versions", {"status": "archived"}, id=db.eq(version["id"]), status="eq.published")
    return {"ok": True}


@router.post("/case-versions/{version_id}/restore")
async def restore(version_id: str, request: Request):
    """Publishes an archived version again, exactly as it was."""
    staff, case, version = await find(request, version_id, to_change=True)
    if version["status"] != "archived":
        raise HTTPException(409, "Only an archived version can be restored")
    await auth.audit(staff, "case_restored", case["organization_id"], case=case["slug"], version=version["version"])
    await db.call("publish_case_version", p_version=version["id"], p_revision=version["revision"], p_admin=staff["id"],
                  p_notes="")
    return {"ok": True}


# ── Images ───────────────────────────────────────────
async def add_image(version_id: str, path: str, image: tuple) -> dict:
    kind, data = image
    [row] = await db.insert("case_assets", {
        "case_version_id": version_id, "source_path": path, "mime_type": kind, "sha256": hashlib.sha256(data).hexdigest(),
        "data_base64": base64.b64encode(data).decode()})
    return {"id": row["id"], "src": path}


@router.post("/case-versions/{version_id}/assets")
async def upload_image(version_id: str, request: Request):
    """The body is the PNG or JPEG file itself."""
    staff, _, version = await find_draft(request, version_id)
    upload_throttle.check(staff["id"])
    data = await read_body(request, ("image/png", "image/jpeg"), word.MAX_FILE_BYTES)
    if len(version["assets"]) >= MAX_IMAGES:
        raise HTTPException(409, f"At most {MAX_IMAGES} images in a case")
    try:
        async with unpacking:
            image = await run_in_threadpool(word.clean_image, data)
    except word.Unreadable as e:
        raise HTTPException(400, str(e))
    return await add_image(version["id"], f"upload/{secrets.token_hex(8)}.{'png' if image[0] == 'image/png' else 'jpg'}", image)


@router.get("/case-versions/{version_id}/assets/{asset_id}")
async def image(version_id: str, asset_id: str, request: Request):
    _, _, version = await find(request, version_id)
    asset = await db.select_one("case_assets", "mime_type,data_base64", id=db.eq(as_uuid(asset_id, "image")),
                                case_version_id=db.eq(version["id"]))
    if not asset:
        raise HTTPException(404, "Image not found")
    return Response(base64.b64decode(asset["data_base64"]), media_type=asset["mime_type"])


@router.delete("/case-versions/{version_id}/assets/{asset_id}")
async def delete_image(version_id: str, asset_id: str, request: Request):
    _, _, version = await find_draft(request, version_id)
    asset_id = as_uuid(asset_id, "image")
    path = next((p for p, i in version["assets"].items() if i == asset_id), None)
    if not path:
        raise HTTPException(404, "Image not found")
    used = {src for src, _, _ in authoring.image_uses(version["content"]["en"])}
    if path in used | {c["image"] for c in (version["rubric"] or {}).get("criteria", [])}:
        raise HTTPException(409, "This image is used in the case or in the rubric. Remove it there first.")
    await db.delete("case_assets", id=db.eq(asset_id), case_version_id=db.eq(version["id"]))
    return {"ok": True}


# ── Word and AI help ─────────────────────────────────
@router.get("/case-template")
async def template(request: Request):
    await auth.require_staff(request)
    return FileResponse(WORD_TEMPLATE, media_type=DOCX, filename="case-template.docx")


@router.post("/cases/import")
async def import_word(request: Request):
    """The body is the .docx file; its name is in X-File-Name. Makes a draft that a person has to go through."""
    staff = await auth.require_staff(request)
    data = await read_body(request, (DOCX,), word.MAX_FILE_BYTES)
    try:
        async with unpacking:
            document = await run_in_threadpool(word.read, data)
    except word.Unreadable as e:
        raise HTTPException(400, str(e))
    if sum(len(b["text"]) for b in document["blocks"]) > importer.MAX_CHARS:
        raise HTTPException(413, "The document is too long: one file should hold one case")
    if not ai.evaluator_ready():
        raise HTTPException(500, "The AI service is not configured")
    ai_throttle.check(staff["id"])
    name = unquote(request.headers.get("x-file-name", ""), errors="replace").rpartition(".")[0]
    title = " ".join("".join(c for c in name if c.isprintable()).split())[:200] or "Case from Word"
    try:
        draft = await importer.sort_document(document, title)
    except ai.ReviewFailed:
        raise HTTPException(502, "The AI could not sort this document. Nothing was saved. Please try again.")
    paths = draft["images"]
    try:
        content = authoring.clean_content(draft["content"], set(paths.values()))
    except authoring.Invalid as e:
        raise HTTPException(400, f"The document cannot be used: {e}")
    whole = {"content": content, "source": draft["source"][:authoring.TEXT_MAX], "report": draft["report"],
             "specialty": draft["specialty"][:authoring.LINE_MAX], "teaser": draft["teaser"][:authoring.LINE_MAX]}
    version_id = await create_draft(staff, **whole)
    try:
        for block, picture in document["images"].items():
            await add_image(version_id, paths[block], picture)
    except db.DatabaseError:
        await db.call("discard_case_draft", p_version=version_id)  # half a draft would refer to images it does not have
        raise
    return {"id": version_id}


@router.post("/case-versions/{version_id}/suggest-criteria")
async def suggest_criteria(version_id: str, request: Request):
    """Suggestions for the rubric, not saved: the author picks and edits them."""
    staff, _, version = await find_draft(request, version_id)
    await read_json(request)
    if found := authoring.errors(authoring.check(version), rubric=False):
        raise HTTPException(409, f"Finish the case first: {found[0]}")
    if not ai.evaluator_ready():
        raise HTTPException(500, "The AI service is not configured")
    ai_throttle.check(staff["id"])
    try:
        return await importer.suggest_criteria(version["content"]["en"], version["assets"])
    except ai.ReviewFailed:
        raise HTTPException(502, "The AI gave no usable answer. Please try again.")
