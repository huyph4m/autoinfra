"""A small safe Markdown renderer (task T55, invariant 14: no active content).

Nothing the author wrote is ever passed through as markup. Every character of the source is
HTML-escaped first, then a fixed set of Markdown constructs is turned into a fixed set of
tags: headings, paragraphs, bold, italic, inline and fenced code, block quotes, lists, rules
and links. Consequently ``<script>``, event handler attributes, raw HTML and SVG all come out
as inert text.

Links are positive-listed: only ``http``, ``https`` and ``mailto`` URLs, and in-page ``#``
anchors, become ``<a href>``; anything else (``javascript:``, ``data:``, ``vbscript:``,
entity- or whitespace-obfuscated variants, relative URLs) is refused and rendered as its
label only. Images are never embedded (no request is made by a rendered script); an image
is shown as its alt text. The renderer performs no I/O and fetches nothing.
"""

from __future__ import annotations

import html
import re

ALLOWED_SCHEMES = ("http", "https", "mailto")
MAX_SCRIPT_BYTES = 256 * 1024
MAX_LINES = 5000
_MAX_URL = 2048

_LINK = re.compile(r"\[([^\[\]\n]{0,300})\]\(([^()\s]{1,2048})(?:\s+&quot;[^\n]{0,200}?&quot;)?\)")
_IMAGE = re.compile(r"!\[([^\[\]\n]{0,300})\]\(([^()\s]{1,2048})\)")
_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_ITALIC = re.compile(
    r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])|(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])"
)
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_BULLET = re.compile(r"^[ \t]{0,3}[-*+][ \t]+(.*)$")
_NUMBERED = re.compile(r"^[ \t]{0,3}\d{1,9}[.)][ \t]+(.*)$")
_RULE = re.compile(r"^[ \t]{0,3}([-*_])([ \t]*\1){2,}[ \t]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(```|~~~)")


def safe_href(url: str) -> str | None:
    """The URL if it is an allowed link target, else ``None``. ``url`` is the raw source text
    (not yet escaped). Control characters and whitespace anywhere refuse it, which also
    defeats ``java\\tscript:`` style obfuscation."""
    if not url or len(url) > _MAX_URL:
        return None
    if any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return None
    if url.startswith("#") and len(url) > 1:
        return url
    scheme, sep, rest = url.partition(":")
    if not sep or scheme.lower() not in ALLOWED_SCHEMES:
        return None
    if scheme.lower() in ("http", "https"):
        # an authority is required and credentials in the URL are refused
        if not rest.startswith("//") or len(rest) <= 2:
            return None
        authority = rest[2:].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if not authority or "@" in authority:
            return None
    elif not rest or rest.startswith("//"):
        return None
    return url


def _inline(escaped: str) -> str:
    """Inline constructs over text that is already HTML-escaped."""
    parts: list[str] = []
    last = 0
    # code spans first so their content is not interpreted further
    for match in _CODE.finditer(escaped):
        parts.append(_inline_no_code(escaped[last : match.start()]))
        parts.append(f"<code>{match.group(1)}</code>")
        last = match.end()
    parts.append(_inline_no_code(escaped[last:]))
    return "".join(parts)


def _link_target(escaped_url: str) -> str | None:
    # the source was escaped as a whole; the allow-list decision is made on the original text
    original = html.unescape(escaped_url)
    # entities in the source were escaped to ``&amp;...``: an entity-obfuscated scheme such as
    # ``&#106;avascript:`` therefore unescapes to itself, has no allowed scheme and is refused
    safe = safe_href(original)
    if safe is None:
        return None
    return html.escape(safe, quote=True)


def _inline_no_code(text: str) -> str:
    stash: list[str] = []

    def hold(markup: str) -> str:
        stash.append(markup)
        return f"\x00{len(stash) - 1}\x00"

    def image(match: re.Match[str]) -> str:
        alt = match.group(1)
        return hold(f"[image: {alt}]" if alt else "[image]")

    def link(match: re.Match[str]) -> str:
        label, target = match.group(1), _link_target(match.group(2))
        if target is None:
            return label
        # the anchor is held back so emphasis markers inside a URL are never interpreted
        return hold(f'<a href="{target}" rel="noopener noreferrer nofollow">{_emphasis(label)}</a>')

    text = _IMAGE.sub(image, text)
    text = _LINK.sub(link, text)
    text = _emphasis(text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)


def _emphasis(text: str) -> str:
    text = _BOLD.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    return _ITALIC.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)


def render_markdown(source: str) -> str:
    """HTML for ``source`` (a fragment, no ``<html>``/``<body>``); see the module docstring."""
    if len(source.encode("utf-8", "replace")) > MAX_SCRIPT_BYTES:
        raise ValueError("the document is over the size limit")  # callers check first
    source = source.replace("\x00", "")
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")[:MAX_LINES]
    out: list[str] = []
    paragraph: list[str] = []
    index = 0

    def flush() -> None:
        if paragraph:
            text = " ".join(paragraph)
            out.append(f"<p>{_inline(html.escape(text, quote=True))}</p>")
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        fence = _FENCE.match(line)
        if fence:
            flush()
            marker = fence.group(1)
            body: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith(marker):
                body.append(lines[index])
                index += 1
            index += 1  # the closing fence (or the end)
            out.append(f"<pre><code>{html.escape(chr(10).join(body), quote=True)}</code></pre>")
            continue
        if not line.strip():
            flush()
            index += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(html.escape(heading.group(2), quote=True))}</h{level}>")
            index += 1
            continue
        if _RULE.match(line):
            flush()
            out.append("<hr>")
            index += 1
            continue
        if line.lstrip().startswith(">"):
            flush()
            quoted: list[str] = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quoted.append(lines[index].lstrip()[1:].lstrip())
                index += 1
            inner = _inline(html.escape(" ".join(quoted), quote=True))
            out.append(f"<blockquote><p>{inner}</p></blockquote>")
            continue
        bullet, numbered = _BULLET.match(line), _NUMBERED.match(line)
        if bullet or numbered:
            flush()
            pattern = _BULLET if bullet else _NUMBERED
            tag = "ul" if bullet else "ol"
            items: list[str] = []
            while index < len(lines):
                found = pattern.match(lines[index])
                if not found:
                    break
                items.append(f"<li>{_inline(html.escape(found.group(1), quote=True))}</li>")
                index += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue
        paragraph.append(line.strip())
        index += 1
    flush()
    return "\n".join(out)
