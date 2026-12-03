"""Package screening and archives (T43 acceptance 3, 5, 6)."""

from __future__ import annotations

import io
import json
import os
import stat
import zipfile
from pathlib import Path
from typing import Any

import pytest

from cyberrange.catalog import (
    DefinitionPackage,
    PackageLimits,
    PackageRejectedError,
    RuleFinding,
    starter_packages,
)
from cyberrange.catalog.package import ICON_FILE, README_FILE, read_archive
from cyberrange.catalog.starters import make_icon

from .definition_support import MARKER, SIM_BODY, SIM_FILE, files, manifest


def build(m: dict[str, Any] | None = None, f: dict[str, bytes] | None = None, **kw: Any):
    return DefinitionPackage.create(m or manifest(), f if f is not None else files(), **kw)


def rejected(**kwargs: Any) -> PackageRejectedError:
    with pytest.raises(PackageRejectedError) as info:
        build(**kwargs)
    return info.value


def everything(error: PackageRejectedError) -> str:
    return json.dumps([error.code, error.message, error.details], default=str)


# ------------------------------------------------------------------ the happy path


def test_a_valid_package_builds_and_has_a_stable_digest() -> None:
    package = build()
    assert package.digest == build().digest
    assert package.digest.startswith("sha256:")
    assert list(package.files) == [SIM_FILE]


def test_the_digest_covers_the_manifest_and_every_file() -> None:
    base = build().digest
    assert build(f=files(iac__extra_txt=b"x")).digest != base  # added file
    assert build(f={SIM_FILE: SIM_BODY + b"# changed\n"}).digest != base  # changed byte
    assert build(manifest(description="other")).digest != base  # changed manifest
    icon = make_icon((1, 2, 3), 0)
    assert build(f=files(**{ICON_FILE: icon})).digest != base


def test_status_is_not_part_of_the_digest() -> None:
    assert build(manifest(status="approved")).digest == build().digest


# --------------------------------------------------------- acceptance 5: screening


def test_an_embedded_credential_is_rejected_without_echoing_it() -> None:
    bodies = [
        f'password = "{MARKER}"\n'.encode(),
        f'variable "admin_password" {{\n  default = "{MARKER}"\n}}\n'.encode(),
        f"url = https://admin:{MARKER}@host.example/\n".encode(),
        f"-----BEGIN PRIVATE KEY-----\n{MARKER}\n-----END PRIVATE KEY-----\n".encode(),
    ]
    for body in bodies:
        error = rejected(f=files(iac__main_tf=body))
        assert error.code == "package_secret_found"
        assert error.details["findings"][0]["path"] == "iac/main.tf"
        assert MARKER not in everything(error)


def test_a_secret_in_structured_and_readme_files_is_found() -> None:
    yaml_body = f"admin_password: {MARKER}\n".encode()
    assert rejected(f=files(iac__vars_yaml=yaml_body)).code == "package_secret_found"
    json_body = json.dumps({"api_token": MARKER}).encode()
    assert rejected(f=files(iac__vars_json=json_body)).code == "package_secret_found"
    readme = f"login with password={MARKER}\n".encode()
    error = rejected(f=files(**{README_FILE: readme}))
    assert error.details["findings"][0]["path"] == README_FILE
    assert MARKER not in everything(error)


def test_references_and_variables_are_not_credentials() -> None:
    body = (
        b'variable "admin_password" {\n  type = string\n}\n'
        b"password = var.admin_password\n"
        b'token = "secret://tenant-a/token"\n'
        b"api_key: ${API_KEY}\n"
    )
    build(f=files(iac__main_tf=body))


def test_a_secret_in_the_manifest_text_is_found() -> None:
    text = (
        "id: acme-sensor\nversion: 1.0.0\ndisplay_name: S\ncategory: security\nkind: sensor\n"
        f"description: 'connect with password={MARKER}'\n"
        "engine: {name: simulated, entry_point: iac/main.sim.yaml}\n"
    )
    error = rejected(m=text)  # type: ignore[arg-type]
    assert error.code == "package_secret_found" and error.details["findings"][0]["path"] == (
        "manifest.yaml"
    )
    assert MARKER not in everything(error)


def test_a_credential_named_schema_property_is_not_a_secret() -> None:
    schema = {"type": "object", "properties": {"admin_password": {"type": "string"}}}
    build(manifest(parameter_schema=schema))


def test_file_types_outside_the_allow_list_are_rejected() -> None:
    for name in ("iac/run.sh", "iac/tool.exe", "iac/a.py", "iac/noext", "iac/x.zip"):
        error = rejected(f={**files(), name: b"data"})
        assert error.code == "package_file_type_forbidden" and error.details["path"] == name


def test_content_is_sniffed_not_trusted_from_the_name() -> None:
    cases = {
        "iac/fake.txt": b"\x7fELF\x02\x01\x01\x00binary",  # binary under a text name
        "iac/latin.tf": "caf\xe9".encode("latin-1"),  # not UTF-8
        "iac/script.txt": b"#!/bin/sh\necho hi\n",  # a script
        "iac/bad.json": b"{not json",
        "iac/bad.yaml": b"a: [unclosed",
        "iac/anchors.yaml": b"a: &x 1\nb: *x\n",
    }
    for name, body in cases.items():
        error = rejected(f={**files(), name: body})
        assert error.code == "package_content_invalid", name
        assert error.details["path"] == name
    assert rejected(f=files(**{ICON_FILE: b"not a png"})).code == "package_content_invalid"
    assert rejected(f=files(**{ICON_FILE: b"<svg onload=alert(1)/>"})).code == (
        "package_content_invalid"
    )


def test_a_png_is_checked_structurally_and_by_size() -> None:
    icon = make_icon((10, 20, 30), 1)
    build(f=files(**{ICON_FILE: icon}))
    assert rejected(f=files(**{ICON_FILE: icon[:-5]})).code == "package_content_invalid"
    corrupted = bytearray(icon)
    corrupted[corrupted.index(b"IDAT") + 10] ^= 0xFF
    assert rejected(f=files(**{ICON_FILE: bytes(corrupted)})).code == "package_content_invalid"
    small = PackageLimits(max_icon_bytes=len(icon) - 1)
    assert rejected(f=files(**{ICON_FILE: icon}), limits=small).code == "package_file_too_large"
    big = make_icon((1, 1, 1), 0, size=64)
    tight = PackageLimits(max_icon_dimension=32)
    assert rejected(f=files(**{ICON_FILE: big}), limits=tight).code == "package_icon_dimensions"


def test_oversize_packages_and_files_are_rejected() -> None:
    limits = PackageLimits(max_file_bytes=100, max_package_bytes=150, max_files=3)
    assert rejected(f=files(iac__big_txt=b"x" * 101), limits=limits).code == (
        "package_file_too_large"
    )
    two = files(iac__a_txt=b"a" * 80, iac__b_txt=b"b" * 80)
    assert rejected(f=two, limits=limits).code == "package_too_large"
    many = {f"iac/f{i}.txt": b"x" for i in range(4)} | files()
    assert rejected(f=many, limits=limits).code == "package_too_many_files"


def test_path_traversal_and_malformed_paths_are_rejected() -> None:
    traversal = ["iac/../x.txt", "../x.txt", "iac/a/../../x.txt", "iac/./x.txt", "iac//x.txt"]
    for path in traversal:
        error = rejected(f={**files(), path: b"x"})
        assert error.code == "package_path_traversal", path
    for path in ("/etc/passwd", "C:/x.txt", "iac\\x.txt", "iac/.hidden.txt", "iac/a b.txt"):
        assert rejected(f={**files(), path: b"x"}).code == "package_path_invalid", path
    assert rejected(f={**files(), "other/x.txt": b"x"}).code == "package_path_invalid"
    assert rejected(f={**files(), "manifest.yaml": b"x"}).code == "package_path_invalid"
    deep = "iac/" + "/".join("d" * 1 for _ in range(8)) + "/x.txt"
    assert rejected(f={**files(), deep: b"x"}).code == "package_path_invalid"


def test_case_insensitive_duplicate_paths_are_rejected() -> None:
    error = rejected(f=files(iac__A_txt=b"a", iac__a_txt=b"b"))
    assert error.code == "package_duplicate_path"


def test_the_entry_point_must_exist_under_iac() -> None:
    assert rejected(f={"iac/other.yaml": b"a: 1\n"}).code == "package_entry_point_missing"
    engine = {"name": "simulated", "entry_point": "README.md"}
    error = rejected(m=manifest(engine=engine), f=files(**{README_FILE: b"# hi\n"}))
    assert error.code == "package_entry_point_missing"


# ------------------------------------------------------------ symlinks, directories


def write_tree(root: Path, m: dict[str, Any] | None = None) -> None:
    import yaml

    (root / "iac").mkdir(parents=True)
    (root / "manifest.yaml").write_text(yaml.safe_dump(m or manifest()), encoding="utf-8")
    (root / SIM_FILE).write_bytes(SIM_BODY)


def test_a_package_directory_loads_and_matches_the_in_memory_digest(tmp_path: Path) -> None:
    write_tree(tmp_path)
    assert DefinitionPackage.from_directory(tmp_path).digest == build().digest


def test_symlinks_are_rejected_in_directories(tmp_path: Path) -> None:
    write_tree(tmp_path)
    secret = tmp_path.parent / "outside.txt"
    secret.write_text("outside\n")
    os.symlink(secret, tmp_path / "iac" / "link.txt")
    with pytest.raises(PackageRejectedError) as info:
        DefinitionPackage.from_directory(tmp_path)
    assert info.value.code == "package_symlink_forbidden"
    assert info.value.details["path"] == "iac/link.txt"


def test_a_symlinked_directory_and_a_fifo_are_rejected(tmp_path: Path) -> None:
    write_tree(tmp_path)
    target = tmp_path.parent / "elsewhere"
    target.mkdir(exist_ok=True)
    os.symlink(target, tmp_path / "iac" / "dir")
    with pytest.raises(PackageRejectedError) as info:
        DefinitionPackage.from_directory(tmp_path)
    assert info.value.code == "package_symlink_forbidden"
    os.unlink(tmp_path / "iac" / "dir")
    os.mkfifo(tmp_path / "iac" / "pipe.txt")
    with pytest.raises(PackageRejectedError) as info:
        DefinitionPackage.from_directory(tmp_path)
    assert info.value.code == "package_special_file_forbidden"


# --------------------------------------------------------------------- archives


def zip_of(entries: dict[str, bytes], *, mode: int = stat.S_IFREG | 0o644) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            archive.writestr(info, body)
    return buffer.getvalue()


def import_rejected(data: bytes, **kw: Any) -> PackageRejectedError:
    with pytest.raises(PackageRejectedError) as info:
        DefinitionPackage.from_archive(data, **kw)
    return info.value


def test_export_then_import_reproduces_the_digest() -> None:
    icon = make_icon((9, 9, 9), 2)
    package = build(f=files(**{ICON_FILE: icon, README_FILE: b"# Hi\n"}))
    archive = package.to_archive()
    assert archive == package.to_archive()  # deterministic bytes
    again = DefinitionPackage.from_archive(archive)
    assert again.digest == package.digest
    assert dict(again.files) == dict(package.files)
    assert again.manifest.status.value == "draft"


def test_every_starter_survives_an_export_import_round_trip() -> None:
    for package in starter_packages():
        assert DefinitionPackage.from_archive(package.to_archive()).digest == package.digest


def test_archive_symlinks_traversal_and_bad_members_are_rejected() -> None:
    import yaml

    from .definition_support import manifest as mf

    manifest_bytes = yaml.safe_dump(mf()).encode()
    ok = {"manifest.yaml": manifest_bytes, SIM_FILE: SIM_BODY}
    DefinitionPackage.from_archive(zip_of(ok))

    link = zip_of({**ok, "iac/link.txt": b"/etc/passwd"}, mode=stat.S_IFLNK | 0o777)
    assert import_rejected(link).code == "package_symlink_forbidden"
    for name in ("../evil.txt", "iac/../../evil.txt", "/abs.txt", "iac\\evil.txt"):
        assert import_rejected(zip_of({**ok, name: b"x"})).code in {
            "package_path_traversal",
            "package_path_invalid",
        }, name
    assert import_rejected(zip_of({SIM_FILE: SIM_BODY})).code == "package_manifest_missing"
    assert import_rejected(b"PK\x03\x04garbage").code == "package_archive_invalid"
    assert import_rejected(b"not a zip at all").code == "package_archive_invalid"
    device = zip_of({**ok, "iac/dev.txt": b""}, mode=stat.S_IFCHR | 0o644)
    assert import_rejected(device).code == "package_special_file_forbidden"


def test_archive_limits_apply_before_decompression() -> None:
    limits = PackageLimits(max_file_bytes=1000, max_package_bytes=1500)
    bomb = zip_of({"manifest.yaml": b"a: 1\n", "iac/zeros.txt": b"0" * 5000})
    assert len(bomb) < limits.max_archive_bytes  # tiny on the wire, large when expanded
    assert import_rejected(bomb, limits=limits).code == "package_file_too_large"
    with pytest.raises(PackageRejectedError) as info:
        read_archive(b"PK\x03\x04" + b"0" * (limits.max_archive_bytes + 1), limits)
    assert info.value.code == "package_too_large"


def test_a_lying_size_header_is_caught() -> None:
    data = bytearray(zip_of({"manifest.yaml": b"a: 1\n", "iac/a.txt": b"hello world\n"}))
    # shrink the declared uncompressed size of the second local header and central entry
    for marker in (b"PK\x03\x04", b"PK\x01\x02"):
        start = 0
        while (at := data.find(marker, start)) != -1:
            name_at = at + (30 if marker == b"PK\x03\x04" else 46)
            if bytes(data[name_at : name_at + 9]) == b"iac/a.txt":
                size_at = at + (22 if marker == b"PK\x03\x04" else 24)
                data[size_at : size_at + 4] = (3).to_bytes(4, "little")
            start = at + 4
    error = import_rejected(bytes(data))
    assert error.code == "package_archive_invalid"


def test_encrypted_members_are_rejected() -> None:
    data = bytearray(zip_of({"manifest.yaml": b"a: 1\n"}))
    for marker, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.find(marker)
        data[at + offset] |= 0x1
    assert import_rejected(bytes(data)).code == "package_archive_invalid"


def test_duplicate_archive_entries_are_rejected() -> None:
    import warnings

    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("manifest.yaml", b"a: 1\n")
            archive.writestr("iac/a.txt", b"one")
            archive.writestr("iac/A.txt", b"two")
    assert import_rejected(buffer.getvalue()).code == "package_duplicate_path"


# ---------------------------------------------------------- acceptance 6: manifest


def test_an_unsupported_schema_keyword_is_rejected_with_its_code_and_path() -> None:
    schema = {"type": "object", "properties": {"n": {"type": "integer", "multipleOf": 2}}}
    error = rejected(m=manifest(parameter_schema=schema))
    assert error.code == "unsupported_schema_keyword"
    assert "properties.n.multipleOf" in error.message
    assert error.details["path"] == "manifest.yaml"
    for bad, code in (
        ({"type": "null"}, "unsupported_schema_type"),
        ({"type": "string", "format": "email"}, "unsupported_schema_format"),
        ({"type": "string", "pattern": "x" * 300}, "schema_too_large"),
        ({"type": "string", "pattern": "("}, "invalid_schema"),
        ({"$ref": "#/x"}, "unsupported_schema_keyword"),
    ):
        assert rejected(m=manifest(parameter_schema=bad)).code == code


def test_a_secret_default_in_the_schema_is_rejected_without_echo() -> None:
    schema = {"type": "string", "default": f"password={MARKER}"}
    error = rejected(m=manifest(parameter_schema=schema))
    assert error.code == "secret_value_forbidden"
    assert MARKER not in everything(error)


def test_a_malformed_manifest_fails_with_a_precise_error() -> None:
    error = rejected(m=manifest(kind="spaceship"))
    assert error.code == "package_manifest_invalid"
    assert any(e["loc"] == "kind" for e in error.details["errors"])
    error = rejected(m={**manifest(), "surprise": 1})
    assert any(
        e["loc"] == "surprise" and e["type"] == "extra_forbidden" for e in error.details["errors"]
    )
    missing = manifest()
    del missing["engine"]
    assert any(e["loc"] == "engine" for e in rejected(m=missing).details["errors"])
    assert rejected(m="a: [unclosed").code == "package_manifest_invalid"  # type: ignore[arg-type]
    assert rejected(m="- a\n- b\n").code == "package_manifest_invalid"  # type: ignore[arg-type]


def test_an_oversize_manifest_is_rejected_before_parsing() -> None:
    limits = PackageLimits(max_manifest_bytes=100)
    error = rejected(m="x: " + "y" * 200, limits=limits)  # type: ignore[arg-type]
    assert error.code == "package_file_too_large"


# ------------------------------------------------------------------------ rules


class Forbid:
    name = "no-todo"

    def check(self, package: DefinitionPackage) -> list[RuleFinding]:
        return [
            RuleFinding("todo_found", "TODO left in file", path)
            for path, data in package.files.items()
            if b"TODO" in data
        ]


class Broken:
    name = "broken"

    def check(self, package: DefinitionPackage) -> list[RuleFinding]:
        raise RuntimeError(f"boom {MARKER}")


class Chatty:
    name = "chatty"

    def check(self, package: DefinitionPackage) -> list[RuleFinding]:
        return [RuleFinding("leak", f"found password={MARKER}", SIM_FILE)]


def test_a_package_rule_can_reject_a_package() -> None:
    build(rules=[Forbid()])
    error = rejected(f=files(iac__a_txt=b"TODO"), rules=[Forbid()])
    assert error.code == "package_rule_failed"
    assert error.details["findings"] == [
        {
            "rule": "no-todo",
            "code": "todo_found",
            "path": "iac/a.txt",
            "message": "TODO left in file",
        }
    ]


def test_a_rule_that_raises_rejects_and_a_rule_message_is_redacted() -> None:
    error = rejected(rules=[Broken()])
    assert error.code == "package_rule_error" and MARKER not in everything(error)
    error = rejected(rules=[Chatty()])
    assert error.code == "package_rule_failed" and MARKER not in everything(error)


def _chunk(kind: bytes, body: bytes) -> bytes:
    import struct
    import zlib

    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def _png_with(*extra: tuple[bytes, bytes], before: bytes = b"IDAT") -> bytes:
    """The starter icon with extra (valid-CRC) chunks inserted before ``before``."""
    icon = make_icon((10, 20, 30), 1)
    at = icon.index(before) - 4
    return icon[:at] + b"".join(_chunk(k, b) for k, b in extra) + icon[at:]


def test_png_text_and_private_chunks_are_refused_even_with_valid_crcs() -> None:
    cases = {
        "tEXt": (b"tEXt", b"Comment\x00password=" + MARKER.encode()),
        "zTXt": (b"zTXt", b"k\x00\x00" + b"x" * 10),
        "iTXt": (b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<script>alert(1)</script>"),
        "prVt": (b"prVt", b"\x00" * 20_000),  # private chunk, also over the size limit
        "eXIf": (b"eXIf", b"MM\x00*"),
    }
    for name, chunk in cases.items():
        error = rejected(f=files(**{ICON_FILE: _png_with(chunk)}))
        assert error.code == "package_icon_chunk_forbidden", name
        assert error.details["path"] == ICON_FILE
        assert MARKER not in everything(error)


def test_a_small_private_chunk_and_a_trailing_chunk_are_refused() -> None:
    assert rejected(f=files(**{ICON_FILE: _png_with((b"prVt", b"hi"))})).code == (
        "package_icon_chunk_forbidden"
    )
    icon = make_icon((1, 2, 3), 0)
    after_iend = icon + _chunk(b"tEXt", b"k\x00v")
    assert rejected(f=files(**{ICON_FILE: after_iend})).code in {
        "package_content_invalid",
        "package_icon_chunk_forbidden",
    }
    # a tEXt chunk smuggled after the image data, before IEND
    late = _png_with((b"tEXt", b"k\x00v"), before=b"IEND")
    assert rejected(f=files(**{ICON_FILE: late})).code == "package_icon_chunk_forbidden"


def test_allowed_ancillary_chunks_pass_once_and_in_order() -> None:
    allowed = [(b"gAMA", b"\x00\x01\x86\xa0"), (b"sRGB", b"\x00"), (b"pHYs", b"\x00" * 8 + b"\x01")]
    build(f=files(**{ICON_FILE: _png_with(*allowed, before=b"IDAT")}))
    twice = _png_with((b"sRGB", b"\x00"), (b"sRGB", b"\x00"))
    assert rejected(f=files(**{ICON_FILE: twice})).code == "package_content_invalid"
    after_data = _png_with((b"gAMA", b"\x00\x01\x86\xa0"), before=b"IEND")
    assert rejected(f=files(**{ICON_FILE: after_data})).code == "package_content_invalid"


def test_png_header_and_structure_are_validated() -> None:
    import struct

    icon = make_icon((9, 9, 9), 2)
    # IHDR with an impossible bit depth for the colour type (valid CRC)
    bad_header = struct.pack(">IIBBBBB", 32, 32, 3, 2, 0, 0, 0)
    start = icon.index(b"IHDR") - 4
    rebuilt = icon[:start] + _chunk(b"IHDR", bad_header) + icon[start + 25 :]
    assert rejected(f=files(**{ICON_FILE: rebuilt})).code == "package_content_invalid"
    # a PLTE whose length is not a multiple of three
    assert (
        rejected(f=files(**{ICON_FILE: _png_with((b"PLTE", b"\x00\x00"), before=b"IDAT")})).code
        == "package_content_invalid"
    )
    # no image data at all
    start = icon.index(b"IDAT") - 4
    end = icon.index(b"IEND") - 4
    assert rejected(f=files(**{ICON_FILE: icon[:start] + icon[end:]})).code == (
        "package_content_invalid"
    )
