"""Load the cases from cases/ and images/ into the private database tables.

Usage (after api/migrations/002_access_and_cases.sql):
    SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python -m api.tools.import_cases

Each case becomes version 1, published. The content is stored exactly as in the file.
Safe to run again: a case whose content is already published is skipped, an interrupted
import is completed, and a case that differs from its published version stops the
import. Published versions are never changed.
"""
import asyncio
import base64
import hashlib
import json
import mimetypes
import sys
from datetime import datetime, timezone
from pathlib import Path

from .. import db

ROOT = Path(__file__).resolve().parent.parent.parent


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_paths(content: dict) -> list:
    results = [*content["exam"].values(), *content["labs"].values(),
               *(s["materials"] for s in (content.get("stages") or {}).values() if s.get("materials"))]
    return sorted({i["src"] for r in results for i in r.get("images") or []})


async def import_case(entry: dict, order: int) -> str:
    slug = entry["id"]
    raw = (ROOT / "cases" / f"{slug}.json").read_bytes()
    content, digest = json.loads(raw), sha256(raw)

    case = await db.select_one("cases", "id", slug=db.eq(slug)) or (
        await db.insert("cases", {"slug": slug, "sort_order": order}))[0]
    version = await db.select_one("case_versions", "id,status,content_sha256", case_id=db.eq(case["id"]),
                                  version="eq.1")
    if version and version["content_sha256"] != digest:
        raise SystemExit(f"{slug}: version 1 in the database differs from the file. Nothing was changed.")
    if version and version["status"] != "draft":
        return "already imported"
    if not version:
        [version] = await db.insert("case_versions", {
            "case_id": case["id"], "version": 1, "status": "draft", "title": content["en"]["case_title"],
            "specialty": entry["specialty"]["en"],
            "teaser": entry["teaser"]["en"], "content": content, "content_sha256": digest})
    stored = {a["source_path"] for a in await db.select("case_assets", "source_path",
                                                        case_version_id=db.eq(version["id"]))}
    paths = image_paths(content["en"])
    for path in paths:
        if path not in stored:
            data = (ROOT / path).read_bytes()
            await db.insert("case_assets", {
                "case_version_id": version["id"], "source_path": path, "mime_type": mimetypes.guess_type(path)[0],
                "sha256": sha256(data), "data_base64": base64.b64encode(data).decode()})
    await db.update("case_versions", {"status": "published", "published_at": datetime.now(timezone.utc).isoformat()},
                    id=db.eq(version["id"]), status="eq.draft")
    return f"imported with {len(paths)} images"


async def main():
    index = json.loads((ROOT / "cases" / "index.json").read_text(encoding="utf-8"))
    for order, entry in enumerate(index):
        print(f"{entry['id']}: {await import_case(entry, order)}")
    await db.client.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except db.DatabaseError as e:
        sys.exit(f"Stopped: {e}. Run the command again to continue.")
