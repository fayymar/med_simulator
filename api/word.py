"""Reads the text, tables and images of a Word file (.docx) without running or fetching anything in it."""
import hashlib
import io
import posixpath
import zipfile
from zlib import error as ZlibError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from PIL import Image, ImageOps

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024       # as stored
MAX_PIXELS = 20_000_000
_MAX_PARTS = 2000
_MAX_XML_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 80 * 1024 * 1024     # everything that is unpacked
_MAX_IMAGES = 30
_MAX_BLOCKS = 3000

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
DOCUMENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


class Unreadable(Exception):
    """The file cannot be used. The message is for the author."""


def clean_image(data: bytes) -> tuple:
    """(type, bytes) of a PNG or JPEG without its hidden data, which may name a patient or a hospital."""
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise Unreadable("The image is too large")
            kind = image.format
            image.load()
            upright = ImageOps.exif_transpose(image)
            options = {"icc_profile": image.info.get("icc_profile")}
            if kind == "JPEG":
                turned = image.getexif().get(0x0112, 1) != 1
                options["quality"] = 95 if turned else "keep"
                upright = upright if turned else image
            else:
                upright.info.pop("exif", None)
            out = io.BytesIO()
            upright.save(out, kind, **options, **({"exif": b"", "comment": b""} if kind == "JPEG" else {}))
    except Unreadable:
        raise
    except Exception:  # Pillow reports damaged files with many kinds of errors
        raise Unreadable("The image cannot be read. Use PNG or JPEG.")
    if out.tell() > MAX_IMAGE_BYTES:
        raise Unreadable(f"The image is too large: at most {MAX_IMAGE_BYTES // 1024 // 1024} MB")
    return ("image/png" if kind == "PNG" else "image/jpeg"), out.getvalue()


class _Archive:
    def __init__(self, data: bytes):
        if data.startswith(b"\xd0\xcf\x11\xe0"):
            raise Unreadable("This is an old .doc file or it has a password. In Word choose Save as → .docx, without a password.")
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError, NotImplementedError):
            raise Unreadable("This is not a Word file (.docx)")
        self.names = {i.filename: i for i in self.zip.infolist()}
        if len(self.zip.infolist()) > _MAX_PARTS or len(self.names) != len(self.zip.infolist()):
            raise Unreadable("The file has an unusual structure and was not opened")
        for name in self.names:
            if name.startswith("/") or "\\" in name or ".." in name.split("/"):
                raise Unreadable("The file has an unusual structure and was not opened")
            if "vbaproject" in name.lower():
                raise Unreadable("The file contains macros. Save it as .docx without macros.")
        self.unpacked = 0

    def read(self, name: str, limit: int) -> bytes:
        """The size written in the archive is not trusted: reading stops at the limit."""
        limit = min(limit, _MAX_TOTAL_BYTES - self.unpacked)
        try:
            with self.zip.open(self.names[name]) as part:
                data = part.read(limit + 1)
        except (zipfile.BadZipFile, ZlibError, RuntimeError, NotImplementedError, EOFError, OSError):
            raise Unreadable("The file is damaged")
        if len(data) > limit:
            raise Unreadable("The file is too large when unpacked")
        self.unpacked += len(data)
        return data

    def xml(self, name: str):
        if name not in self.names:
            raise Unreadable("This is not a Word file (.docx)")
        try:
            return fromstring(self.read(name, _MAX_XML_BYTES), forbid_dtd=True)
        except (ParseError, DefusedXmlException, ValueError):
            raise Unreadable("The file is damaged or has an unusual structure")


def _local(element) -> str:
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


class _Reader:
    """Walks the body in reading order. Blocks: {id, kind: heading | text | row | image, text}."""

    def __init__(self, archive: _Archive):
        self.archive, self.blocks, self.images, self.notes = archive, [], {}, []
        self.counts, self.by_digest = {}, {}
        kinds = {o.get("PartName", "").lstrip("/"): o.get("ContentType") for o in archive.xml("[Content_Types].xml")}
        self.main = next((name for name, kind in kinds.items() if kind == DOCUMENT_TYPE), None)
        if not self.main:
            raise Unreadable("This is not a Word document (.docx). Templates and files with macros are not accepted.")
        folder, name = posixpath.split(self.main)
        links = posixpath.join(folder, "_rels", f"{name}.rels")
        self.targets = {}
        for link in archive.xml(links) if links in archive.names else []:
            # Links to other places are never followed.
            target = link.get("Target", "")
            self.targets[link.get("Id")] = None if link.get("TargetMode") == "External" else (
                target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target)))

    def note(self, message: str):
        if message not in self.notes:
            self.notes.append(message)

    def add(self, kind: str, letter: str, text: str) -> str:
        if len(self.blocks) >= _MAX_BLOCKS:
            raise Unreadable("The document is too long")
        self.counts[letter] = self.counts.get(letter, 0) + 1
        self.blocks.append({"id": f"{letter}{self.counts[letter]}", "kind": kind, "text": text})
        return self.blocks[-1]["id"]

    def inline(self, element, texts: list, pictures: list):
        """Text and pictures inside a paragraph, text boxes included. Deleted text of tracked changes is not in w:t."""
        for child in element:
            name = _local(child)
            if name == "t" and child.tag.startswith(W):
                texts.append(child.text or "")
            elif name in ("tab", "br", "cr") and child.tag.startswith(W):
                texts.append(" ")
            elif name in ("blip", "imagedata"):
                pictures.append(child.get(f"{R}embed") or child.get(f"{R}id") or child.get(f"{R}link"))
            elif name in ("chart", "relIds"):
                self.note("A chart or a diagram was not read. Insert it as a picture, or type its data.")
            elif name in ("oMath", "oMathPara"):
                self.note("A formula was not read. Type it as text.")
            elif name in ("pPr", "rPr", "Fallback", "instrText", "del", "moveFrom"):
                continue
            else:
                self.inline(child, texts, pictures)
                if name == "p":
                    texts.append(" ")

    def paragraph(self, element):
        texts, pictures = [], []
        self.inline(element, texts, pictures)
        if text := " ".join("".join(texts).split()):
            style = element.find(f"{W}pPr/{W}pStyle")
            heading = style is not None and style.get(f"{W}val", "").lower().startswith(("heading", "title"))
            self.add("heading" if heading else "text", "P", text)
        self.pictures(pictures)

    def table(self, element):
        for row in element.iter(f"{W}tr"):
            cells, pictures = [], []
            for cell in row.iter(f"{W}tc"):
                texts = []
                for part in cell:
                    if _local(part) in ("p", "sdt"):  # nested tables give their own rows
                        self.inline(part, texts, pictures)
                        texts.append(" ")
                cells.append(" ".join("".join(texts).split()))
            if any(cells):
                self.add("row", "T", " | ".join(cells))
            self.pictures(pictures)

    def pictures(self, links: list):
        for link in links:
            name = self.targets.get(link)
            if not name or name not in self.archive.names:
                self.note("A linked picture was not read: only pictures stored in the file are.")
                continue
            data = self.archive.read(name, 2 * MAX_FILE_BYTES)
            digest = hashlib.sha256(data).hexdigest()
            if digest in self.by_digest:
                continue
            if len(self.images) >= _MAX_IMAGES:
                raise Unreadable(f"The document has more than {_MAX_IMAGES} pictures")
            try:
                image = clean_image(data)
            except Unreadable:
                self.note("A picture was not read: only PNG and JPEG are, up to "
                          f"{MAX_IMAGE_BYTES // 1024 // 1024} MB. Add it by hand.")
                continue
            block = self.add("image", "I", "[picture]")
            self.by_digest[digest] = block
            self.images[block] = image

    def body(self, element):
        for child in element:
            name = _local(child)
            if name == "p":
                self.paragraph(child)
            elif name == "tbl":
                self.table(child)
            elif name not in ("sectPr", "del", "moveFrom"):
                self.body(child)


def read(data: bytes) -> dict:
    """{blocks, images: {block ID: (type, bytes)}, notes: what was not read}."""
    archive = _Archive(data)
    reader = _Reader(archive)
    root = archive.xml(reader.main)
    try:
        reader.body(root.find(f"{W}body") if root.find(f"{W}body") is not None else [])
    except RecursionError:
        raise Unreadable("The file has an unusual structure and was not opened")
    parts = " ".join(archive.names)
    if "word/header" in parts or "word/footer" in parts:
        reader.note("Headers and footers were not read.")
    if any(f"word/{p}.xml" in archive.names for p in ("comments", "footnotes", "endnotes")):
        reader.note("Comments and footnotes, if there are any, were not read.")
    if not any(b["kind"] in ("text", "row") for b in reader.blocks):
        raise Unreadable("There is no text in this document")
    return {"blocks": reader.blocks, "images": reader.images, "notes": reader.notes}
