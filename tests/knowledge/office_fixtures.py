"""Dynamic in-memory OOXML (.pptx / .docx) test fixture builders (T82).

All Office containers are built in memory with ``zipfile``; no binary ``.pptx`` or ``.docx`` files
are committed to the repository, and no fixture ever contains real macro bytecode.
"""

from __future__ import annotations

import io
import struct
import xml.sax.saxutils as saxutils
import zipfile
from collections.abc import Mapping, Sequence

PNG_TINY = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 24
JPEG_TINY = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def make_zip(
    entries: Sequence[tuple[str, bytes]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    stored_entries: Sequence[tuple[str, bytes]] = (),
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, payload in entries:
            zf.writestr(name, payload)
        for name, payload in stored_entries:
            zf.writestr(name, payload, compress_type=zipfile.ZIP_STORED)
    return buf.getvalue()


def make_pptx(
    slides: Sequence[tuple[str, str]] = (("Overview", "Speaker notes for slide 1."),),
    *,
    slide_order: Sequence[int] | None = None,
    thumbnail: tuple[str, bytes] | None = None,
    external_hyperlink: str | None = None,
    extra_entries: Sequence[tuple[str, bytes]] = (),
    stored_entries: Sequence[tuple[str, bytes]] = (),
    override_entries: Mapping[str, bytes] | None = None,
    main_content_type: str = (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    ),
    extra_content_type_overrides: Sequence[tuple[str, str]] = (),
    extra_pres_rels: Sequence[tuple[str, str, str, str | None]] = (),
    extra_slide1_rels: Sequence[tuple[str, str, str, str | None]] = (),
    title_ph_types: Mapping[int, str | None] | None = None,
) -> bytes:
    """Build a valid ECMA-376 ``.pptx`` in memory from ``(title, notes)`` pairs."""
    overrides_map = dict(override_entries or {})
    count = len(slides)
    order = list(slide_order) if slide_order is not None else list(range(1, count + 1))

    ct_overrides = [
        f'<Override PartName="/ppt/presentation.xml" ContentType="{main_content_type}"/>'
    ]
    for idx in range(1, count + 1):
        ct_overrides.append(
            f'<Override PartName="/ppt/slides/slide{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        )
        if slides[idx - 1][1]:
            ct_overrides.append(
                f'<Override PartName="/ppt/notesSlides/notesSlide{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
            )
    for part_name, ct in extra_content_type_overrides:
        ct_overrides.append(f'<Override PartName="{part_name}" ContentType="{ct}"/>')

    ct_defaults = [
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Default Extension="png" ContentType="image/png"/>',
        '<Default Extension="jpeg" ContentType="image/jpeg"/>',
        '<Default Extension="jpg" ContentType="image/jpeg"/>',
    ]
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + "".join(ct_defaults)
        + "".join(ct_overrides)
        + "</Types>"
    ).encode("utf-8")

    root_rel_items = [
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/>'
    ]
    if thumbnail is not None:
        thumb_path, _ = thumbnail
        root_rel_items.append(
            '<Relationship Id="rIdThumb" '
            'Type="http://schemas.openxmlformats.org/package/2006/relationships/'
            'metadata/thumbnail" '
            f'Target="{thumb_path}"/>'
        )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(root_rel_items)
        + "</Relationships>"
    ).encode("utf-8")

    sld_id_elems: list[str] = []
    pres_rel_elems: list[str] = []
    for pos, file_idx in enumerate(order, start=1):
        rid = f"rIdSlide{file_idx}"
        sld_id_elems.append(f'<p:sldId id="{255 + pos}" r:id="{rid}"/>')
        pres_rel_elems.append(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
            f'Target="slides/slide{file_idx}.xml"/>'
        )
    for rid, rtype, target, mode in extra_pres_rels:
        mode_attr = f' TargetMode="{mode}"' if mode else ""
        pres_rel_elems.append(
            f'<Relationship Id="{rid}" Type="{rtype}" Target="{target}"{mode_attr}/>'
        )

    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<p:sldIdLst>{''.join(sld_id_elems)}</p:sldIdLst>"
        "</p:presentation>"
    ).encode()

    pres_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(pres_rel_elems)
        + "</Relationships>"
    ).encode("utf-8")

    files: list[tuple[str, bytes]] = [
        ("[Content_Types].xml", content_types_xml),
        ("_rels/.rels", root_rels_xml),
        ("ppt/presentation.xml", presentation_xml),
        ("ppt/_rels/presentation.xml.rels", pres_rels_xml),
    ]

    for idx, (title, notes) in enumerate(slides, start=1):
        esc_title = saxutils.escape(title)
        ph_kind = (title_ph_types or {}).get(idx, "title")
        ph_el = f'<p:ph type="{ph_kind}"/>' if ph_kind is not None else "<p:ph/>"
        link_el = ""
        if idx == 1 and external_hyperlink:
            link_el = (
                '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Body"/><p:cNvSpPr/><p:nvPr>'
                '<p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
                "<p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:rPr>"
                '<a:hlinkClick r:id="rIdLink1"/></a:rPr><a:t>Reference</a:t></a:r></a:p>'
                "</p:txBody></p:sp>"
            )
        slide_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<p:cSld><p:spTree>"
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/><p:cNvSpPr/>'
            f"<p:nvPr>{ph_el}</p:nvPr></p:nvSpPr>"
            f"<p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>{esc_title}</a:t></a:r></a:p>"
            "</p:txBody></p:sp>"
            f"{link_el}"
            "</p:spTree></p:cSld></p:sld>"
        ).encode()
        files.append((f"ppt/slides/slide{idx}.xml", slide_xml))

        slide_rel_items: list[str] = []
        if notes:
            slide_rel_items.append(
                '<Relationship Id="rIdNotes1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/notesSlide" '
                f'Target="../notesSlides/notesSlide{idx}.xml"/>'
            )
            notes_paras = "".join(
                f"<a:p><a:r><a:t>{saxutils.escape(line)}</a:t></a:r></a:p>"
                for line in notes.split("\n")
            )
            # Include a slide-number placeholder (type="sldNum") to verify it is excluded from notes
            notes_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image"/><p:cNvSpPr/>'
                '<p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
                '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder"/><p:cNvSpPr/>'
                '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
                f"<p:spPr/><p:txBody><a:bodyPr/>{notes_paras}</p:txBody></p:sp>"
                '<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number"/><p:cNvSpPr/>'
                '<p:nvPr><p:ph type="sldNum" idx="10"/></p:nvPr></p:nvSpPr>'
                f'<p:spPr/><p:txBody><a:bodyPr/><a:p><a:fld id="f1" type="slidenum">'
                f"<a:t>{idx}</a:t></a:fld></a:p></p:txBody></p:sp>"
                "</p:spTree></p:cSld></p:notes>"
            ).encode()
            files.append((f"ppt/notesSlides/notesSlide{idx}.xml", notes_xml))

        if idx == 1 and external_hyperlink:
            slide_rel_items.append(
                '<Relationship Id="rIdLink1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/hyperlink" '
                f'Target="{saxutils.escape(external_hyperlink)}" TargetMode="External"/>'
            )
        if idx == 1:
            for rid, rtype, target, mode in extra_slide1_rels:
                mode_attr = f' TargetMode="{mode}"' if mode else ""
                slide_rel_items.append(
                    f'<Relationship Id="{rid}" Type="{rtype}" Target="{target}"{mode_attr}/>'
                )

        if slide_rel_items:
            s_rels_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(slide_rel_items)
                + "</Relationships>"
            ).encode("utf-8")
            files.append((f"ppt/slides/_rels/slide{idx}.xml.rels", s_rels_xml))

    if thumbnail is not None:
        files.append(thumbnail)

    final_files: list[tuple[str, bytes]] = []
    for name, payload in files:
        final_files.append((name, overrides_map.pop(name, payload)))
    for name, payload in overrides_map.items():
        final_files.append((name, payload))
    final_files.extend(extra_entries)
    return make_zip(final_files, stored_entries=stored_entries)


def make_docx(
    paragraphs: Sequence[str] = ("Cyber Range Architecture Specification",),
    *,
    external_hyperlink: str | None = None,
    extra_doc_rels: Sequence[tuple[str, str, str, str | None]] = (),
    extra_entries: Sequence[tuple[str, bytes]] = (),
) -> bytes:
    """Build a valid ECMA-376 ``.docx`` in memory."""
    content_types_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        b'<Default Extension="rels" '
        b'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        b'<Default Extension="xml" ContentType="application/xml"/>'
        b'<Override PartName="/word/document.xml" '
        b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        b"</Types>"
    )

    root_rels_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        b'relationships/officeDocument" '
        b'Target="word/document.xml"/>'
        b"</Relationships>"
    )

    p_xml = "".join(
        f"<w:p><w:r><w:t>{saxutils.escape(text)}</w:t></w:r></w:p>" for text in paragraphs
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<w:body>{p_xml}</w:body></w:document>"
    ).encode()

    files: list[tuple[str, bytes]] = [
        ("[Content_Types].xml", content_types_xml),
        ("_rels/.rels", root_rels_xml),
        ("word/document.xml", document_xml),
    ]

    doc_rels: list[str] = []
    if external_hyperlink:
        doc_rels.append(
            '<Relationship Id="rIdLink1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            f'Target="{saxutils.escape(external_hyperlink)}" TargetMode="External"/>'
        )
    for rid, rtype, target, mode in extra_doc_rels:
        mode_attr = f' TargetMode="{mode}"' if mode else ""
        doc_rels.append(f'<Relationship Id="{rid}" Type="{rtype}" Target="{target}"{mode_attr}/>')
    if doc_rels:
        files.append(
            (
                "word/_rels/document.xml.rels",
                (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    + "".join(doc_rels)
                    + "</Relationships>"
                ).encode("utf-8"),
            )
        )

    files.extend(extra_entries)
    return make_zip(files)


def make_encrypted_ole2_package() -> bytes:
    """Synthetic MS-OFFCRYPTO OLE2 Compound File header + EncryptedPackage markers."""
    ole2_header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 48
    markers = "EncryptionInfo".encode("utf-16-le") + "EncryptedPackage".encode("utf-16-le")
    return ole2_header + markers + b"\x00" * 128


def set_zip_encrypted_flag(zip_bytes: bytes) -> bytes:
    """Flip bit 0 (encrypted) in both Local File Header and Central Directory."""
    data = bytearray(zip_bytes)
    if data[:4] == b"PK\x03\x04":
        flags = struct.unpack_from("<H", data, 6)[0] | 0x0001
        struct.pack_into("<H", data, 6, flags)
    cd_idx = data.find(b"PK\x01\x02")
    if cd_idx != -1:
        flags = struct.unpack_from("<H", data, cd_idx + 8)[0] | 0x0001
        struct.pack_into("<H", data, cd_idx + 8, flags)
    return bytes(data)


def spoof_zip_uncompressed_sizes(zip_bytes: bytes, fake_size: int = 64) -> bytes:
    """Forge ``file_size`` in Local File Headers and Central Directory entries to ``fake_size``
    so only streaming decompression detects the real uncompressed payload."""
    data = bytearray(zip_bytes)
    pos = 0
    while True:
        idx = data.find(b"PK\x03\x04", pos)
        if idx == -1:
            break
        struct.pack_into("<I", data, idx + 22, fake_size)
        name_len, extra_len = struct.unpack_from("<HH", data, idx + 26)
        comp_size = struct.unpack_from("<I", data, idx + 18)[0]
        pos = idx + 30 + name_len + extra_len + comp_size

    pos = 0
    while True:
        idx = data.find(b"PK\x01\x02", pos)
        if idx == -1:
            break
        struct.pack_into("<I", data, idx + 24, fake_size)
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", data, idx + 28)
        pos = idx + 46 + name_len + extra_len + comment_len
    return bytes(data)
