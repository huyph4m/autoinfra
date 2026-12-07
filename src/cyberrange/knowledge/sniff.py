"""Content sniffing for uploads (tasks T55, T82; invariant 14).

The type of an upload is decided from its *bytes*, never from its file name, and the type the
client declared must agree with what the bytes are. The allow-list is closed: MP4, WebM and Ogg
video, PDF, macro-free OOXML ``.pptx`` and ``.docx`` documents (validated as containers in
:mod:`cyberrange.knowledge.office`), PNG, JPEG, GIF and plain text. HTML, SVG, scripts, plain ZIP
archives and anything unknown are refused (fail closed). A plain text file must be valid UTF-8
without control characters and must not look like markup, so a text upload cannot smuggle active
content.
"""

from __future__ import annotations

from dataclasses import dataclass

from cyberrange.knowledge.office import (
    OOXML_DOCX_TYPE,
    OOXML_PPTX_TYPE,
    sniff_ooxml,
)

VIDEO_TYPES = frozenset({"video/mp4", "video/webm", "video/ogg"})
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif"})
DOCUMENT_TYPES = frozenset({"application/pdf", "text/plain", OOXML_DOCX_TYPE, OOXML_PPTX_TYPE})
PRESENTATION_TYPES = frozenset({OOXML_PPTX_TYPE})
ATTACHMENT_TYPES = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/gif",
        "text/plain",
        OOXML_DOCX_TYPE,
        OOXML_PPTX_TYPE,
    }
)
TEXT_DECLARATIONS = frozenset({"text/plain", "text/markdown", "text/csv"})
HEAD_BYTES = 4096
_MARKUP_MARKERS = (
    b"<!doctype",
    b"<html",
    b"<svg",
    b"<script",
    b"<iframe",
    b"<object",
    b"<embed",
    b"<?xml",
    b"<body",
    b"<head",
    b"<meta",
    b"<link",
    b"<style",
    b"<img",
    b"javascript:",
)


@dataclass(frozen=True)
class Sniffed:
    media_type: str
    """The type the bytes are (what is stored and served)."""


def sniff(head: bytes) -> str | None:
    """The media type of content that starts with ``head`` (the first ``HEAD_BYTES``), or
    ``None`` when it is not on the allow-list."""
    if head[4:8] == b"ftyp" and len(head) >= 12:
        return "video/mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3" and b"webm" in head[:64]:
        return "video/webm"
    if head[:4] == b"OggS":
        return "video/ogg"
    if head[:5] == b"%PDF-":
        return "application/pdf"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"PK\x03\x04":
        return sniff_ooxml(head)
    return "text/plain" if _is_plain_text(head) else None


def _is_plain_text(head: bytes) -> bool:
    if not head:
        return False
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as exc:
        # the window may cut a multi-byte character in half; anything else is not text
        if exc.start < len(head) - 4:
            return False
        text = head[: exc.start].decode("utf-8")
    if any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in text):
        return False
    lowered = head.lower()
    return not any(marker in lowered for marker in _MARKUP_MARKERS)


def check_declared(declared: str, actual: str) -> bool:
    """Whether the client's declared type agrees with the sniffed one. Text may be declared
    as plain text, Markdown or CSV (all served as ``text/plain``)."""
    declared = declared.split(";", 1)[0].strip().lower()
    if actual == "text/plain":
        return declared in TEXT_DECLARATIONS
    return declared == actual
