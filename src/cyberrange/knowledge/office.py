"""Safe in-memory OOXML (.pptx / .docx) container validation and PPTX outline extraction (T82).

Implements amendment A4.6, decision D24 and safety invariant 14 using the Python standard library
only, without extracting any file to disk, spawning any process or making any network request:

* **Size limit before parsing**: total byte length is checked against ``max_bytes`` before opening
  the ZIP container.
* **Encrypted packages refused** (``office_encrypted``): OLE2 compound files (MS-OFFCRYPTO
  ``D0 CF 11 E0``), ``EncryptedPackage`` / ``EncryptionInfo`` parts, and ZIP-encrypted entries.
* **Archive bomb & path defenses**: bounded entry count (``office_too_many_entries``), bounded
  total uncompressed size (``office_uncompressed_too_large``), bounded overall and per-entry
  compression ratio (``office_compression_ratio_exceeded``) verified while streaming decompressed
  bytes (never trusting ZIP header sizes alone), and strict OPC entry-name validation rejecting
  leading slashes, backslashes, ``.`` / ``..`` segments, drive letters/colons, control characters,
  symlinks and duplicate names (``office_unsafe_entry_name``).
* **Active & external content refused**:
  - macros: ``vbaProject.bin``, ``vbaData.xml``, macro-enabled content types and VBA relationships
    (``office_macro_forbidden``);
  - embedded OLE objects, packages and ActiveX controls by path, content type, relationship or XML
    element (``office_embedded_object_forbidden``);
  - external relationships (``TargetMode="External"``) other than standard hyperlinks, and
    internal targets with URI schemes, UNC paths or package-escaping ``..``
    (``office_external_relationship_forbidden`` / ``office_unsafe_entry_name``);
  - any ``<!DOCTYPE`` or ``<!ENTITY`` / DTD declaration in any XML part, scanned after encoding
    normalization and before ``xml.etree.ElementTree`` parses a byte (``office_xml_dtd_forbidden``).
* **Required OOXML parts**: ``[Content_Types].xml``, ``_rels/.rels`` and a verified PresentationML
  (``.pptx``) or WordprocessingML (``.docx``) main document part (``office_missing_required_part``),
  so renamed plain ZIPs and other archive formats are rejected.
* **PPTX outline & thumbnail extraction**: ordered slides from ``<p:sldIdLst>``, slide titles,
  speaker notes screened for control characters and credential-looking text, and optional embedded
  raster thumbnail (``image/png``, ``image/jpeg``, ``image/gif``) verified by content bytes.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from pydantic_core import PydanticCustomError

from cyberrange.domain import DomainValidationError
from cyberrange.knowledge.errors import ContentTooLargeError, UploadRejectedError
from cyberrange.knowledge.models import (
    MAX_PRESENTATION_SLIDES,
    PresentationOutline,
    PresentationSlide,
    clean_text,
)

OOXML_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
OOXML_PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
OOXML_TYPES = frozenset({OOXML_DOCX_TYPE, OOXML_PPTX_TYPE})

MAX_OOXML_ENTRIES = 2_500
MAX_OOXML_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_OOXML_XML_PART_BYTES = 16 * 1024 * 1024
MAX_OOXML_THUMBNAIL_BYTES = 10 * 1024 * 1024
MAX_OOXML_COMPRESSION_RATIO = 100.0

_STREAM_CHUNK = 64 * 1024
_RATIO_MIN_BYTES = 4096
_MIN_UNCOMPRESSED_FLOOR = 65_536
_UNCOMPRESSED_MULTIPLIER = 8

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0"
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"

_CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_PKG_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_OFFICE_DOC_REL_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
    }
)
_SLIDE_REL_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/slide",
    }
)
_NOTES_REL_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/notesSlide",
    }
)
_THUMBNAIL_REL_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/metadata/thumbnail",
    }
)
_HYPERLINK_REL_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink",
    }
)

_PPTX_MAIN_CONTENT_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    }
)
_DOCX_MAIN_CONTENT_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    }
)

_PML_NAMESPACES = frozenset(
    {
        "http://schemas.openxmlformats.org/presentationml/2006/main",
        "http://purl.oclc.org/ooxml/presentationml/main",
    }
)
_DML_NAMESPACES = frozenset(
    {
        "http://schemas.openxmlformats.org/drawingml/2006/main",
        "http://purl.oclc.org/ooxml/drawingml/main",
    }
)
_WML_NAMESPACES = frozenset(
    {
        "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "http://purl.oclc.org/ooxml/wordprocessingml/main",
    }
)
_REL_ATTR_NAMESPACES = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)

_XML_EXTENSIONS = (".xml", ".rels", ".vml", ".svg", ".xhtml", ".html", ".htm", ".xsl", ".xslt")
_DTD_MARKERS = ("<!doctype", "<!entity", "<!element", "<!attlist", "<!notation")
_XINCLUDE_MARKER = "http://www.w3.org/2001/xinclude"
_XML_DECL_ENCODING_RE = re.compile(r"(<\?xml\b[^?]*?\bencoding\s*=\s*)(['\"])[^'\"]*\2", re.I)
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_WHITESPACE_RUN_RE = re.compile(r"[ \t\r\n]+")

_MACRO_SUFFIXES = ("vbaproject.bin", "vbadata.xml", ".bas", ".cls", ".frm", ".xla", ".xlam")
_MACRO_CONTENT_TYPE_MARKERS = (
    "macroenabled",
    "vbaproject",
    "vbadata",
    "ms-office.vba",
    "macrosheet",
    "xlm",
)
_EMBEDDED_CONTENT_TYPE_MARKERS = (
    "oleobject",
    "activex",
    "embeddedpackage",
)
_FORBIDDEN_EMBED_REL_TAILS = (
    "/oleobject",
    "/package",
    "/control",
    "/activex",
    "/activexcontrol",
)
_FORBIDDEN_ACTIVE_ELEMENTS = frozenset({"oleObj", "OLEObject", "control"})
_NOTES_NON_BODY_PH_TYPES = frozenset({"sldImg", "sldNum", "dt", "hdr", "ftr"})


@dataclass(frozen=True)
class OoxmlLimits:
    """Container safety limits applied before storing any Office upload."""

    max_entries: int = MAX_OOXML_ENTRIES
    max_uncompressed_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES
    max_xml_part_bytes: int = MAX_OOXML_XML_PART_BYTES
    max_thumbnail_bytes: int = MAX_OOXML_THUMBNAIL_BYTES
    max_compression_ratio: float = MAX_OOXML_COMPRESSION_RATIO


@dataclass(frozen=True)
class ExtractedThumbnail:
    """Raster thumbnail extracted in memory from a validated ``.pptx`` package."""

    data: bytes
    media_type: str
    name: str


@dataclass(frozen=True)
class OoxmlInspection:
    """Validated OOXML media type and (for ``.pptx``) extracted outline & thumbnail."""

    media_type: str
    outline: PresentationOutline | None = None
    thumbnail: ExtractedThumbnail | None = None


def _read_bounded_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    parts: list[bytes] = []
    total = 0
    with zf.open(info, "r") as stream:
        while chunk := stream.read(_STREAM_CHUNK):
            total += len(chunk)
            if total > limit:
                raise UploadRejectedError(
                    "Office archive part exceeds the size limit",
                    code="office_uncompressed_too_large",
                )
            parts.append(chunk)
    return b"".join(parts)


def _sniff_raster_image(head: bytes) -> str | None:
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _split_tag(tag: str) -> tuple[str, str]:
    if tag.startswith("{"):
        ns, _, local = tag[1:].partition("}")
        return ns, local
    return "", tag


def _rel_id_attr(elem: ET.Element) -> str | None:
    for ns in _REL_ATTR_NAMESPACES:
        val = elem.get(f"{{{ns}}}id")
        if val:
            return val
    return elem.get("r:id")


def _source_size_and_head(source: bytes | Path | BinaryIO) -> tuple[int, bytes]:
    if isinstance(source, bytes):
        return len(source), source[:16]
    if isinstance(source, Path):
        try:
            size = source.stat().st_size
        except FileNotFoundError:
            raise UploadRejectedError("upload not found", code="upload_invalid") from None
        if size <= 0:
            return size, b""
        with source.open("rb") as handle:
            return size, handle.read(16)
    pos = source.tell()
    source.seek(0, os.SEEK_END)
    size = source.tell()
    source.seek(0)
    head = source.read(16)
    source.seek(pos)
    return size, head


def _validate_entry_name(name: str, *, is_dir: bool, external_attr: int) -> str:
    if not name or len(name) > 512:
        raise UploadRejectedError("unsafe archive entry name", code="office_unsafe_entry_name")
    if "\\" in name or ":" in name or name.startswith("/") or "//" in name:
        raise UploadRejectedError("unsafe archive entry name", code="office_unsafe_entry_name")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise UploadRejectedError("unsafe archive entry name", code="office_unsafe_entry_name")
    unix_mode = (external_attr >> 16) & 0o170000
    if unix_mode == 0o120000:  # POSIX symlink
        raise UploadRejectedError("symlink entry is forbidden", code="office_unsafe_entry_name")
    trimmed = name[:-1] if (is_dir and name.endswith("/")) else name
    if not trimmed or trimmed.endswith("/"):
        raise UploadRejectedError("unsafe archive entry name", code="office_unsafe_entry_name")
    segments = trimmed.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise UploadRejectedError(
                "path traversal in archive entry name", code="office_unsafe_entry_name"
            )
    return trimmed


def _check_entry_path_policy(normalized: str) -> None:
    lower = normalized.lower()
    segments = lower.split("/")
    basename = segments[-1]
    if lower in ("encryptioninfo", "encryptedpackage") or basename in (
        "encryptioninfo",
        "encryptedpackage",
    ):
        raise UploadRejectedError("encrypted Office package", code="office_encrypted")
    if (
        any(lower.endswith(sfx) for sfx in _MACRO_SUFFIXES)
        or "vbaproject" in lower
        or any(seg == "vba" for seg in segments)
    ):
        raise UploadRejectedError("macros are not allowed", code="office_macro_forbidden")
    if (
        any(seg in ("embeddings", "activex") for seg in segments)
        or basename.startswith("oleobject")
        or basename.startswith("activex")
    ):
        raise UploadRejectedError(
            "embedded OLE objects and ActiveX controls are not allowed",
            code="office_embedded_object_forbidden",
        )


def _probe_raw_chunk_for_dtd(chunk: bytes) -> None:
    """Fast scan on leading bytes of any entry so renamed XML parts cannot smuggle DTDs."""
    if _sniff_raster_image(chunk[:32]) is not None:
        return
    candidates = [chunk.decode("latin-1", errors="ignore").lower()]
    if b"\x00" in chunk:
        for enc in ("utf-16-le", "utf-16-be"):
            with contextlib.suppress(Exception):
                candidates.append(chunk.decode(enc, errors="ignore").lower())
    for text in candidates:
        if any(marker in text for marker in _DTD_MARKERS):
            raise UploadRejectedError(
                "XML DTD and entity declarations are not allowed",
                code="office_xml_dtd_forbidden",
            )


def _decode_and_screen_xml(raw: bytes) -> str:
    if raw.startswith((b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")):
        raise UploadRejectedError("unsupported XML encoding", code="office_invalid_xml")
    try:
        if raw.startswith(b"\xff\xfe") or (len(raw) >= 4 and raw[0] == 0x3C and raw[1] == 0x00):
            text = raw.decode("utf-16") if raw.startswith(b"\xff\xfe") else raw.decode("utf-16-le")
        elif raw.startswith(b"\xfe\xff") or (len(raw) >= 4 and raw[0] == 0x00 and raw[1] == 0x3C):
            text = raw.decode("utf-16") if raw.startswith(b"\xfe\xff") else raw.decode("utf-16-be")
        else:
            if b"\x00" in raw:
                raise UploadRejectedError("NUL byte in XML part", code="office_invalid_xml")
            text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UploadRejectedError("malformed XML encoding", code="office_invalid_xml") from None

    if "\x00" in text:
        raise UploadRejectedError("NUL character in XML part", code="office_invalid_xml")
    lowered = text.lower()
    if any(marker in lowered for marker in _DTD_MARKERS) or _XINCLUDE_MARKER in lowered:
        raise UploadRejectedError(
            "XML DTD and entity declarations are not allowed",
            code="office_xml_dtd_forbidden",
        )
    return _XML_DECL_ENCODING_RE.sub(r'\1"UTF-8"', text, count=1)


def _parse_xml_bytes(raw: bytes) -> ET.Element:
    cleaned = _decode_and_screen_xml(raw)
    try:
        return ET.fromstring(cleaned)
    except ET.ParseError:
        raise UploadRejectedError(
            "malformed XML in Office document", code="office_invalid_xml"
        ) from None


def _check_no_forbidden_elements(root: ET.Element) -> None:
    for elem in root.iter():
        _, local = _split_tag(elem.tag)
        if local in _FORBIDDEN_ACTIVE_ELEMENTS:
            raise UploadRejectedError(
                "embedded OLE objects and ActiveX controls are not allowed",
                code="office_embedded_object_forbidden",
            )


def _resolve_opc_target(rels_path: str, target: str) -> str | None:
    """Resolve an internal OPC relationship target relative to the owning part, rejecting schemes,
    UNC paths and ``..`` segments that escape the package root."""
    if not target:
        raise UploadRejectedError("empty relationship target", code="office_invalid_xml")
    if (
        target.startswith(("//", "\\\\"))
        or _URI_SCHEME_RE.match(target)
        or any(ord(c) < 32 or ord(c) == 127 for c in target)
    ):
        raise UploadRejectedError(
            "external target in internal relationship",
            code="office_external_relationship_forbidden",
        )
    path_part, _, _fragment = target.partition("#")
    if not path_part:
        return None  # in-part fragment reference (#bookmark)
    if "\\" in path_part or ":" in path_part:
        raise UploadRejectedError(
            "unsafe relationship target path", code="office_unsafe_entry_name"
        )
    if path_part.startswith("/"):
        stack: list[str] = []
        rel = path_part[1:]
    else:
        # e.g. "_rels/.rels" -> base ""; "ppt/_rels/presentation.xml.rels" -> base "ppt"
        parent = rels_path.rsplit("/", 1)[0] if "/" in rels_path else ""
        if parent == "_rels":
            base_dir = ""
        elif parent.endswith("/_rels"):
            base_dir = parent[: -len("/_rels")]
        else:
            base_dir = parent
        stack = [s for s in base_dir.split("/") if s]
        rel = path_part

    for seg in rel.split("/"):
        if not seg or seg == ".":
            raise UploadRejectedError(
                "unsafe relationship target path", code="office_unsafe_entry_name"
            )
        if seg == "..":
            if not stack:
                raise UploadRejectedError(
                    "relationship target escapes package root",
                    code="office_unsafe_entry_name",
                )
            stack.pop()
        else:
            stack.append(seg)
    if not stack:
        raise UploadRejectedError(
            "unsafe relationship target path", code="office_unsafe_entry_name"
        )
    resolved = "/".join(stack)
    _check_entry_path_policy(resolved)
    return resolved


@dataclass(frozen=True)
class _Relationship:
    id: str
    rel_type: str
    target: str
    external: bool
    resolved_target: str | None


def _parse_rels(rels_path: str, root: ET.Element) -> dict[str, _Relationship]:
    if root.tag != f"{{{_PKG_RELS_NS}}}Relationships":
        raise UploadRejectedError("invalid relationships XML", code="office_invalid_xml")
    out: dict[str, _Relationship] = {}
    for child in root:
        if child.tag != f"{{{_PKG_RELS_NS}}}Relationship":
            continue
        rid = (child.get("Id") or "").strip()
        rtype = (child.get("Type") or "").strip()
        target = (child.get("Target") or "").strip()
        mode = (child.get("TargetMode") or "Internal").strip().lower()
        if not rid or not rtype or not target:
            raise UploadRejectedError("incomplete relationship entry", code="office_invalid_xml")

        rtype_lower = rtype.lower()
        if "/vbaproject" in rtype_lower or "/vbadata" in rtype_lower or "macro" in rtype_lower:
            raise UploadRejectedError("macros are not allowed", code="office_macro_forbidden")
        if any(rtype_lower.endswith(tail) for tail in _FORBIDDEN_EMBED_REL_TAILS):
            raise UploadRejectedError(
                "embedded OLE objects and ActiveX controls are not allowed",
                code="office_embedded_object_forbidden",
            )

        if mode == "external":
            if rtype not in _HYPERLINK_REL_TYPES:
                raise UploadRejectedError(
                    "external relationships other than hyperlinks are not allowed",
                    code="office_external_relationship_forbidden",
                )
            out[rid] = _Relationship(rid, rtype, target, True, None)
        elif mode in ("", "internal"):
            resolved = _resolve_opc_target(rels_path, target)
            out[rid] = _Relationship(rid, rtype, target, False, resolved)
        else:
            raise UploadRejectedError(
                "unsupported relationship TargetMode",
                code="office_external_relationship_forbidden",
            )
    return out


def _rels_path_for(part_path: str) -> str:
    if "/" in part_path:
        parent, name = part_path.rsplit("/", 1)
        return f"{parent}/_rels/{name}.rels"
    return f"_rels/{part_path}.rels"


def _parse_content_types(root: ET.Element) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(defaults_by_ext_lower, overrides_by_part_lower)`` after screening all types."""
    if root.tag != f"{{{_CONTENT_TYPES_NS}}}Types":
        raise UploadRejectedError(
            "invalid [Content_Types].xml root", code="office_missing_required_part"
        )
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for child in root:
        ct = (child.get("ContentType") or "").strip()
        ct_lower = ct.lower()
        if any(marker in ct_lower for marker in _MACRO_CONTENT_TYPE_MARKERS):
            raise UploadRejectedError("macros are not allowed", code="office_macro_forbidden")
        if any(marker in ct_lower for marker in _EMBEDDED_CONTENT_TYPE_MARKERS):
            raise UploadRejectedError(
                "embedded OLE objects and ActiveX controls are not allowed",
                code="office_embedded_object_forbidden",
            )
        if child.tag == f"{{{_CONTENT_TYPES_NS}}}Default":
            ext = (child.get("Extension") or "").strip().lstrip(".").lower()
            if ext and ct:
                defaults[ext] = ct_lower
        elif child.tag == f"{{{_CONTENT_TYPES_NS}}}Override":
            part = (child.get("PartName") or "").strip()
            if not part.startswith("/") or "\\" in part or ".." in part.split("/"):
                raise UploadRejectedError(
                    "unsafe PartName in [Content_Types].xml", code="office_unsafe_entry_name"
                )
            overrides[part.lstrip("/").lower()] = ct_lower
    return defaults, overrides


def _content_type_of(part_path: str, defaults: dict[str, str], overrides: dict[str, str]) -> str:
    lower = part_path.lower()
    if lower in overrides:
        return overrides[lower]
    ext = lower.rsplit(".", 1)[-1] if "." in lower else ""
    return defaults.get(ext, "")


def _shape_paragraphs(tx_body: ET.Element) -> list[str]:
    paragraphs: list[str] = []
    for child in tx_body:
        ns, local = _split_tag(child.tag)
        if local != "p" or (ns and ns not in _DML_NAMESPACES):
            continue
        chunks: list[str] = []
        for desc in child.iter():
            d_ns, d_local = _split_tag(desc.tag)
            if d_ns and d_ns not in _DML_NAMESPACES:
                continue
            if d_local == "t" and desc.text:
                chunks.append(desc.text)
            elif d_local == "br":
                chunks.append("\n")
            elif d_local == "tab":
                chunks.append("\t")
        paragraphs.append("".join(chunks))
    return paragraphs


def _shape_placeholder(sp: ET.Element) -> tuple[str | None, str | None, str]:
    """Return ``(ph_type, ph_idx, cNvPr_name)`` for a ``<p:sp>`` element, or ``(None, None, name)``
    when the shape has no ``<p:ph>`` placeholder."""
    c_name = ""
    has_ph = False
    ph_type: str | None = None
    ph_idx: str | None = None
    for child in sp:
        ns, local = _split_tag(child.tag)
        if local == "nvSpPr" and (not ns or ns in _PML_NAMESPACES):
            for nv_child in child:
                _, nv_local = _split_tag(nv_child.tag)
                if nv_local == "cNvPr":
                    c_name = nv_child.get("name") or ""
                elif nv_local == "nvPr":
                    for pr in nv_child:
                        _, pr_local = _split_tag(pr.tag)
                        if pr_local == "ph":
                            has_ph = True
                            ph_type = pr.get("type")
                            ph_idx = pr.get("idx")
    if not has_ph:
        return ("__no_ph__", None, c_name)
    return (ph_type, ph_idx, c_name)


def _iter_shapes(container: ET.Element) -> list[ET.Element]:
    shapes: list[ET.Element] = []
    for child in container:
        ns, local = _split_tag(child.tag)
        if ns and ns not in _PML_NAMESPACES:
            continue
        if local == "sp":
            shapes.append(child)
        elif local in ("cSld", "spTree", "grpSp"):
            shapes.extend(_iter_shapes(child))
    return shapes


def _shape_text_paragraphs(sp: ET.Element) -> list[str]:
    for child in sp:
        ns, local = _split_tag(child.tag)
        if local == "txBody" and (not ns or ns in _PML_NAMESPACES):
            return _shape_paragraphs(child)
    return []


def _screen_outline_text(value: str, what: str, *, multiline: bool) -> str:
    try:
        return clean_text(value, what, multiline=multiline)
    except PydanticCustomError as exc:
        raise UploadRejectedError(str(exc), code=exc.type) from None


def _extract_slide_title(slide_root: ET.Element) -> str:
    shapes = _iter_shapes(slide_root)
    primary: list[str] = []
    default_title_ph: list[str] = []
    named_title: list[str] = []

    for sp in shapes:
        ph_type, ph_idx, c_name = _shape_placeholder(sp)
        paras = _shape_text_paragraphs(sp)
        raw_joined = " ".join(p.strip() for p in paras if p.strip())
        joined = _WHITESPACE_RUN_RE.sub(" ", raw_joined).strip()
        if not joined:
            continue
        if ph_type in ("title", "ctrTitle"):
            primary.append(joined)
        elif ph_type is None and ph_idx is None:
            default_title_ph.append(joined)
        elif c_name.lower().startswith("title"):
            named_title.append(joined)

    chosen = (primary or default_title_ph or named_title or [""])[0][:500]
    return _screen_outline_text(chosen, "slide title", multiline=False)


def _extract_notes_text(notes_root: ET.Element) -> str:
    shapes = _iter_shapes(notes_root)
    body_paragraphs: list[str] = []
    fallback_paragraphs: list[str] = []

    for sp in shapes:
        ph_type, ph_idx, _ = _shape_placeholder(sp)
        if ph_type in _NOTES_NON_BODY_PH_TYPES:
            continue
        paras = [p.replace("\r\n", "\n").replace("\r", "\n") for p in _shape_text_paragraphs(sp)]
        text = "\n".join(paras).strip()
        if not text:
            continue
        if ph_type == "body" or (ph_type is None and ph_idx == "1"):
            body_paragraphs.append(text)
        elif ph_type == "__no_ph__":
            fallback_paragraphs.append(text)

    chosen_parts = body_paragraphs or fallback_paragraphs
    raw_notes = "\n\n".join(chosen_parts)[:20_000]
    return _screen_outline_text(raw_notes, "slide notes", multiline=True)


def _extract_thumbnail(
    root_rels: dict[str, _Relationship],
    thumbnails_raw: dict[str, bytes],
    defaults: dict[str, str],
    overrides: dict[str, str],
) -> ExtractedThumbnail | None:
    target_path: str | None = None
    for rel in root_rels.values():
        if rel.rel_type in _THUMBNAIL_REL_TYPES and not rel.external and rel.resolved_target:
            target_path = rel.resolved_target
            break
    if target_path is None:
        for candidate in thumbnails_raw:
            if candidate.lower().startswith("docprops/thumbnail."):
                target_path = candidate
                break
    if target_path is None:
        return None
    raw = thumbnails_raw.get(target_path.lower())
    if raw is None or not raw:
        return None
    sniffed = _sniff_raster_image(raw[:32])
    declared_ct = _content_type_of(target_path, defaults, overrides)
    lower_path = target_path.lower()
    claims_raster = declared_ct in ("image/png", "image/jpeg", "image/gif") or lower_path.endswith(
        (".png", ".jpg", ".jpeg", ".gif")
    )
    if sniffed is None:
        if claims_raster:
            raise UploadRejectedError(
                "embedded thumbnail does not match its raster image type",
                code="office_invalid_thumbnail",
            )
        return None  # e.g. legacy WMF/EMF thumbnail: ignored safely, never served
    if declared_ct in ("image/png", "image/jpeg", "image/gif") and declared_ct != sniffed:
        raise UploadRejectedError(
            "embedded thumbnail content type disagrees with its bytes",
            code="office_invalid_thumbnail",
        )
    basename = target_path.rsplit("/", 1)[-1]
    return ExtractedThumbnail(data=raw, media_type=sniffed, name=basename)


def inspect_ooxml(
    source: bytes | Path | BinaryIO,
    *,
    max_bytes: int,
    limits: OoxmlLimits | None = None,
) -> OoxmlInspection:
    """Validate an OOXML ``.pptx`` or ``.docx`` container in memory and, for ``.pptx``, extract its
    screened slide outline and optional raster thumbnail.

    Raises :class:`UploadRejectedError` with a stable ``code`` on any violation before anything is
    committed to storage.
    """
    lim = limits or OoxmlLimits()
    archive_size, head = _source_size_and_head(source)
    if archive_size <= 0:
        raise UploadRejectedError("empty Office document", code="upload_invalid")
    if archive_size > max_bytes:
        raise UploadRejectedError(
            f"document exceeds the {max_bytes}-byte limit", code="upload_too_large"
        )
    if head[:4] == _OLE2_MAGIC:
        raise UploadRejectedError(
            "encrypted or legacy OLE2 Office packages are not allowed",
            code="office_encrypted",
        )
    if head[:4] != _ZIP_LOCAL_MAGIC:
        raise UploadRejectedError("invalid Office ZIP container", code="office_invalid_archive")

    effective_max_uncompressed = min(
        lim.max_uncompressed_bytes,
        max(max_bytes * _UNCOMPRESSED_MULTIPLIER, _MIN_UNCOMPRESSED_FLOOR),
    )

    zf_source: Path | BinaryIO = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        with zipfile.ZipFile(zf_source, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise UploadRejectedError(
                    "empty Office ZIP container", code="office_missing_required_part"
                )
            if len(infos) > lim.max_entries:
                raise UploadRejectedError(
                    f"Office archive has too many entries (at most {lim.max_entries})",
                    code="office_too_many_entries",
                )

            seen_lower: set[str] = set()
            file_infos: list[tuple[str, str, zipfile.ZipInfo]] = []
            declared_uncompressed = 0

            for info in infos:
                if info.flag_bits & 0x1:
                    raise UploadRejectedError(
                        "encrypted ZIP entries are not allowed", code="office_encrypted"
                    )
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise UploadRejectedError(
                        "unsupported ZIP compression method", code="office_invalid_archive"
                    )
                is_dir = info.is_dir()
                normalized = _validate_entry_name(
                    info.filename, is_dir=is_dir, external_attr=info.external_attr
                )
                norm_lower = normalized.lower()
                if is_dir:
                    if info.file_size != 0:
                        raise UploadRejectedError(
                            "directory entry carries unexpected data",
                            code="office_invalid_archive",
                        )
                    _check_entry_path_policy(normalized)
                    continue
                if norm_lower in seen_lower:
                    raise UploadRejectedError(
                        "duplicate archive entry name", code="office_unsafe_entry_name"
                    )
                seen_lower.add(norm_lower)
                _check_entry_path_policy(normalized)

                if info.file_size < 0 or info.compress_size < 0:
                    raise UploadRejectedError(
                        "invalid archive entry size", code="office_invalid_archive"
                    )
                if (
                    info.file_size > _RATIO_MIN_BYTES
                    and info.file_size / max(info.compress_size, 1) > lim.max_compression_ratio
                ):
                    raise UploadRejectedError(
                        "Office archive entry exceeds the compression-ratio limit",
                        code="office_compression_ratio_exceeded",
                    )
                declared_uncompressed += info.file_size
                if (
                    declared_uncompressed > _RATIO_MIN_BYTES
                    and declared_uncompressed / max(archive_size, 1) > lim.max_compression_ratio
                ):
                    raise UploadRejectedError(
                        "Office archive exceeds the compression-ratio limit",
                        code="office_compression_ratio_exceeded",
                    )
                if declared_uncompressed > effective_max_uncompressed:
                    raise UploadRejectedError(
                        "Office archive uncompressed size exceeds the limit",
                        code="office_uncompressed_too_large",
                    )
                file_infos.append((normalized, norm_lower, info))

            if "[content_types].xml" not in seen_lower or "_rels/.rels" not in seen_lower:
                raise UploadRejectedError(
                    "archive is missing required OOXML package parts",
                    code="office_missing_required_part",
                )

            # Stream every entry in bounded chunks to verify real decompressed sizes & ratios
            # without keeping large binary media parts (ppt/media/*, word/media/*) in memory.
            xml_raw: dict[str, tuple[str, bytes]] = {}
            thumbnails_raw: dict[str, bytes] = {}
            total_actual = 0

            for normalized, norm_lower, info in file_infos:
                is_xml_candidate = norm_lower.endswith(_XML_EXTENSIONS)
                is_thumb_candidate = norm_lower.startswith("docprops/thumbnail.") or (
                    "thumbnail" in norm_lower and not is_xml_candidate
                )
                entry_actual = 0
                buf: list[bytes] | None = [] if (is_xml_candidate or is_thumb_candidate) else None
                first_chunk = True

                with zf.open(info, "r") as stream:
                    while chunk := stream.read(_STREAM_CHUNK):
                        if first_chunk:
                            _probe_raw_chunk_for_dtd(chunk[:512])
                            first_chunk = False
                        c_len = len(chunk)
                        entry_actual += c_len
                        total_actual += c_len
                        if (
                            entry_actual > _RATIO_MIN_BYTES
                            and entry_actual / max(info.compress_size, 1)
                            > lim.max_compression_ratio
                        ) or (
                            total_actual > _RATIO_MIN_BYTES
                            and total_actual / max(archive_size, 1) > lim.max_compression_ratio
                        ):
                            raise UploadRejectedError(
                                "Office archive exceeds the compression-ratio limit",
                                code="office_compression_ratio_exceeded",
                            )
                        if total_actual > effective_max_uncompressed:
                            raise UploadRejectedError(
                                "Office archive uncompressed size exceeds the limit",
                                code="office_uncompressed_too_large",
                            )
                        if is_xml_candidate and entry_actual > lim.max_xml_part_bytes:
                            raise UploadRejectedError(
                                "XML part in Office archive exceeds the part limit",
                                code="office_uncompressed_too_large",
                            )
                        if is_thumb_candidate and entry_actual > lim.max_thumbnail_bytes:
                            buf = None
                            is_thumb_candidate = False
                        if buf is not None:
                            buf.append(chunk)

                if is_xml_candidate and buf is not None:
                    xml_raw[norm_lower] = (normalized, b"".join(buf))
                elif is_thumb_candidate and buf is not None:
                    thumbnails_raw[norm_lower] = b"".join(buf)

            # Parse and screen [Content_Types].xml first, then ensure any additional XML-typed
            # parts declared via ContentType overrides/defaults were also captured & screened.
            ct_root = _parse_xml_bytes(xml_raw["[content_types].xml"][1])
            defaults, overrides = _parse_content_types(ct_root)

            for normalized, norm_lower, info in file_infos:
                if norm_lower in xml_raw:
                    continue
                ct = _content_type_of(normalized, defaults, overrides)
                if "xml" in ct:
                    raw_extra = _read_bounded_entry(zf, info, lim.max_xml_part_bytes)
                    _probe_raw_chunk_for_dtd(raw_extra[:512])
                    xml_raw[norm_lower] = (normalized, raw_extra)

            # If a non-standard thumbnail path is named in _rels/.rels, read it safely if small.
            parsed_xml: dict[str, ET.Element] = {"[content_types].xml": ct_root}
            parsed_rels: dict[str, dict[str, _Relationship]] = {}

            for norm_lower, (normalized, raw_bytes) in xml_raw.items():
                if norm_lower == "[content_types].xml":
                    continue
                elem = _parse_xml_bytes(raw_bytes)
                _check_no_forbidden_elements(elem)
                parsed_xml[norm_lower] = elem
                if norm_lower.endswith(".rels"):
                    parsed_rels[norm_lower] = _parse_rels(normalized, elem)

            root_rels = parsed_rels.get("_rels/.rels", {})
            for rel in root_rels.values():
                if (
                    rel.rel_type in _THUMBNAIL_REL_TYPES
                    and not rel.external
                    and rel.resolved_target
                ):
                    t_lower = rel.resolved_target.lower()
                    if t_lower not in thumbnails_raw and t_lower in seen_lower:
                        for _, nl, info in file_infos:
                            if nl == t_lower and info.file_size <= lim.max_thumbnail_bytes:
                                thumbnails_raw[nl] = _read_bounded_entry(
                                    zf, info, lim.max_thumbnail_bytes
                                )
                                break

    except UploadRejectedError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, OSError):
        raise UploadRejectedError(
            "corrupt or malformed Office ZIP container", code="office_invalid_archive"
        ) from None

    # Locate and verify the main officeDocument part from _rels/.rels
    main_rel: _Relationship | None = None
    for rel in root_rels.values():
        if rel.rel_type in _OFFICE_DOC_REL_TYPES:
            if rel.external or not rel.resolved_target:
                raise UploadRejectedError(
                    "officeDocument relationship must target an internal part",
                    code="office_missing_required_part",
                )
            main_rel = rel
            break
    if main_rel is None or main_rel.resolved_target is None:
        raise UploadRejectedError(
            "archive is missing the main officeDocument relationship",
            code="office_missing_required_part",
        )

    main_part = main_rel.resolved_target
    main_lower = main_part.lower()
    main_root = parsed_xml.get(main_lower)
    if main_root is None:
        raise UploadRejectedError(
            "main officeDocument part is missing from the archive",
            code="office_missing_required_part",
        )

    main_ct = _content_type_of(main_part, defaults, overrides)
    main_ns, main_local = _split_tag(main_root.tag)

    if main_ct in _DOCX_MAIN_CONTENT_TYPES:
        if main_local != "document" or main_ns not in _WML_NAMESPACES:
            raise UploadRejectedError(
                "WordprocessingML document root is invalid",
                code="office_missing_required_part",
            )
        has_body = any(
            _split_tag(ch.tag) in {(ns, "body") for ns in _WML_NAMESPACES} for ch in main_root
        )
        if not has_body:
            raise UploadRejectedError(
                "WordprocessingML document is missing <w:body>",
                code="office_missing_required_part",
            )
        return OoxmlInspection(media_type=OOXML_DOCX_TYPE)

    if main_ct in _PPTX_MAIN_CONTENT_TYPES:
        if main_local != "presentation" or main_ns not in _PML_NAMESPACES:
            raise UploadRejectedError(
                "PresentationML presentation root is invalid",
                code="office_missing_required_part",
            )
        outline = _extract_presentation_outline(main_part, main_root, parsed_xml, parsed_rels)
        thumbnail = _extract_thumbnail(root_rels, thumbnails_raw, defaults, overrides)
        return OoxmlInspection(
            media_type=OOXML_PPTX_TYPE,
            outline=outline,
            thumbnail=thumbnail,
        )

    raise UploadRejectedError(
        "archive is not a supported macro-free .pptx or .docx document",
        code="office_missing_required_part",
    )


def _extract_presentation_outline(
    main_part: str,
    main_root: ET.Element,
    parsed_xml: dict[str, ET.Element],
    parsed_rels: dict[str, dict[str, _Relationship]],
) -> PresentationOutline:
    main_rels = parsed_rels.get(_rels_path_for(main_part).lower(), {})

    sld_rids: list[str] = []
    for child in main_root:
        ns, local = _split_tag(child.tag)
        if local == "sldIdLst" and (not ns or ns in _PML_NAMESPACES):
            for sld_el in child:
                s_ns, s_local = _split_tag(sld_el.tag)
                if s_local == "sldId" and (not s_ns or s_ns in _PML_NAMESPACES):
                    rid = _rel_id_attr(sld_el)
                    if not rid:
                        raise UploadRejectedError(
                            "slide entry in presentation.xml is missing r:id",
                            code="office_missing_required_part",
                        )
                    sld_rids.append(rid)

    if len(sld_rids) > MAX_PRESENTATION_SLIDES:
        raise UploadRejectedError(
            f"presentation exceeds the {MAX_PRESENTATION_SLIDES}-slide limit",
            code="too_many_slides",
        )

    slides: list[PresentationSlide] = []
    for idx, rid in enumerate(sld_rids, start=1):
        rel = main_rels.get(rid)
        if (
            rel is None
            or rel.external
            or rel.resolved_target is None
            or rel.rel_type not in _SLIDE_REL_TYPES
        ):
            raise UploadRejectedError(
                "presentation slide relationship is missing or invalid",
                code="office_missing_required_part",
            )
        slide_part = rel.resolved_target
        slide_root = parsed_xml.get(slide_part.lower())
        if slide_root is None:
            raise UploadRejectedError(
                "referenced slide XML part is missing from the archive",
                code="office_missing_required_part",
            )
        s_ns, s_local = _split_tag(slide_root.tag)
        if s_local != "sld" or s_ns not in _PML_NAMESPACES:
            raise UploadRejectedError(
                "slide XML root is invalid",
                code="office_missing_required_part",
            )

        title = _extract_slide_title(slide_root)

        notes = ""
        slide_rels = parsed_rels.get(_rels_path_for(slide_part).lower(), {})
        for s_rel in slide_rels.values():
            if (
                s_rel.rel_type in _NOTES_REL_TYPES
                and not s_rel.external
                and s_rel.resolved_target is not None
            ):
                notes_root = parsed_xml.get(s_rel.resolved_target.lower())
                if notes_root is None:
                    raise UploadRejectedError(
                        "referenced notesSlide XML part is missing from the archive",
                        code="office_missing_required_part",
                    )
                notes = _extract_notes_text(notes_root)
                break

        try:
            slides.append(PresentationSlide(number=idx, title=title, notes=notes))
        except (DomainValidationError, ContentTooLargeError) as exc:
            raise UploadRejectedError(exc.message, code=exc.code) from None

    return PresentationOutline(slide_count=len(slides), slides=tuple(slides))


def sniff_ooxml(data: bytes) -> str | None:
    """Return ``OOXML_PPTX_TYPE`` or ``OOXML_DOCX_TYPE`` when ``data`` is a complete, valid OOXML
    package within default limits; otherwise ``None``."""
    if len(data) < 30 or data[:4] != _ZIP_LOCAL_MAGIC:
        return None
    try:
        return inspect_ooxml(data, max_bytes=len(data)).media_type
    except UploadRejectedError:
        return None
