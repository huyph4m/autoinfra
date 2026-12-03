"""Node definition packages: the unit that is registered, reviewed, approved and exported.

A package is a *manifest* (a :class:`~cyberrange.domain.NodeDefinition`) plus files:

* ``iac/...`` - the infrastructure-as-code of the declared engine (text files only);
* ``icon.png`` - an optional icon (a real PNG, sniffed from its bytes);
* ``README.md`` - an optional readme.

Everything that accepts package bytes (registration, import, a directory on disk) goes
through the same screening, and it fails closed: a limit exceeded, a path that is not a plain
relative path, a symlink or other non-regular file, a file type outside the allow-list, a
file whose *content* is not what its type promises, an embedded credential, a failing
:class:`PackageRule` - each is a :class:`~cyberrange.catalog.errors.PackageRejectedError`
with a stable code and the offending path (and line or limit). Diagnostics never echo file
content, so a secret found in a file is reported by location only.

The package *digest* covers the manifest (without its status, like ``NodeDefinition.digest``)
and the SHA-256 of every file by path, so a changed byte anywhere is a different package.
Limits of the secret screen (the kernel's value patterns, plus the key/value and HCL checks
here): it recognises PEM blocks, URL passwords, ``password=``-style assignments, device
credential lines and well-known token formats. It does **not** recognise a credential that is
only a value - an ``Authorization: Bearer <token>`` header line, a base64-wrapped or otherwise
encoded credential, or a high-entropy string under an innocuous key - so reviewers still read
what they approve. Icons carry no free text at all (the PNG chunk allow-list), and
``icon.png`` is therefore not text-screened.

Export writes a deterministic zip and import reads it back through the same screening, so
export followed by import reproduces the digest.
"""

from __future__ import annotations

import io
import os
import re
import stat
import struct
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from cyberrange.catalog.errors import PackageRejectedError
from cyberrange.domain import (
    DomainValidationError,
    NodeDefinition,
    canonical_hash,
    dump_yaml,
    find_forbidden_content,
    hash_bytes,
    is_secret_key,
    is_secret_ref,
    load_json,
    load_yaml,
    looks_like_secret_value,
)

MANIFEST_FILE = "manifest.yaml"
IAC_DIR = "iac"
ICON_FILE = "icon.png"
README_FILE = "README.md"
PACKAGE_SCHEMA_VERSION = 1

ALLOWED_IAC_SUFFIXES: frozenset[str] = frozenset(
    {
        ".tf",
        ".tfvars",
        ".hcl",
        ".yaml",
        ".yml",
        ".json",
        ".j2",
        ".tpl",
        ".txt",
        ".md",
        ".cfg",
        ".conf",
        ".ini",
    }
)
"""File types allowed under ``iac/`` (decided by the name, then confirmed from the content)."""

_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_ZIP_MAGIC = b"PK\x03\x04"

_SCHEMA_CODES = frozenset(
    {
        "unsupported_schema_keyword",
        "unsupported_schema_type",
        "unsupported_schema_format",
        "invalid_schema",
        "schema_too_deep",
        "schema_too_large",
        "secret_value_forbidden",
        "value_too_long",
    }
)


@dataclass(frozen=True)
class PackageLimits:
    """Size and shape limits, all enforced before a byte is parsed."""

    max_files: int = 64
    max_file_bytes: int = 256 * 1024
    max_package_bytes: int = 2 * 1024 * 1024
    max_icon_bytes: int = 32 * 1024
    max_icon_dimension: int = 512
    max_path_length: int = 200
    max_path_depth: int = 6
    max_manifest_bytes: int = 64 * 1024

    @property
    def max_archive_bytes(self) -> int:
        """The most a zip may weigh: the package limit plus archive overhead."""
        return self.max_package_bytes + 64 * 1024


DEFAULT_LIMITS = PackageLimits()


# --------------------------------------------------------------------------- rules


@dataclass(frozen=True)
class RuleFinding:
    """One problem a :class:`PackageRule` found. ``message`` must not quote file content."""

    code: str
    message: str
    path: str | None = None


@runtime_checkable
class PackageRule(Protocol):
    """A pluggable screening rule over a whole package (T52 adds the engine rules).

    ``check`` returns the findings (an empty sequence passes). A rule that raises is a
    rejection: the registry never lets a broken rule wave a package through.
    """

    name: str

    def check(self, package: DefinitionPackage) -> Sequence[RuleFinding]: ...


# ------------------------------------------------------------------------- package


def _reject(code: str, message: str, **details: Any) -> PackageRejectedError:
    return PackageRejectedError(message, code=code, details=details)


@dataclass(frozen=True)
class DefinitionPackage:
    """A screened package: manifest plus files (path -> bytes, sorted, read-only).

    Build one with :meth:`create` (screens), :meth:`from_directory` or :meth:`from_archive`;
    the constructor itself trusts its arguments.
    """

    manifest: NodeDefinition
    files: Mapping[str, bytes]
    manifest_text: str = field(default="", compare=False, repr=False)

    def __post_init__(self) -> None:
        ordered = {path: bytes(self.files[path]) for path in sorted(self.files)}
        object.__setattr__(self, "files", MappingProxyType(ordered))

    # -------------------------------------------------------------- identity

    @property
    def file_digests(self) -> dict[str, str]:
        return {path: hash_bytes(data) for path, data in self.files.items()}

    @property
    def digest(self) -> str:
        """``sha256:`` over the manifest digest and every file's digest, by path."""
        return canonical_hash(
            {
                "package_schema": PACKAGE_SCHEMA_VERSION,
                "manifest": self.manifest.digest,
                "files": self.file_digests,
            }
        )

    @property
    def total_bytes(self) -> int:
        return sum(len(data) for data in self.files.values())

    def iac_files(self) -> dict[str, bytes]:
        prefix = IAC_DIR + "/"
        return {p: d for p, d in self.files.items() if p.startswith(prefix)}

    def text(self, path: str) -> str:
        """A text file's content (UTF-8, validated at build time)."""
        return self.files[path].decode("utf-8")

    # ------------------------------------------------------------- building

    @classmethod
    def create(
        cls,
        manifest: str | Mapping[str, Any] | NodeDefinition,
        files: Mapping[str, bytes],
        *,
        rules: Iterable[PackageRule] = (),
        limits: PackageLimits = DEFAULT_LIMITS,
    ) -> DefinitionPackage:
        """Parse, screen and freeze a package; raises ``PackageRejectedError`` otherwise."""
        definition, text = parse_manifest(manifest, limits=limits)
        clean = check_files(files, limits)
        package = cls(manifest=definition, files=clean, manifest_text=text)
        screen_package(package, rules=rules, limits=limits)
        return package

    @classmethod
    def from_directory(
        cls,
        directory: str | Path,
        *,
        rules: Iterable[PackageRule] = (),
        limits: PackageLimits = DEFAULT_LIMITS,
    ) -> DefinitionPackage:
        """Read a package folder. Symlinks and other non-regular files are refused, and sizes
        are checked from ``lstat`` before any file is read."""
        root = Path(directory)
        try:
            root_mode = os.lstat(root).st_mode
        except OSError:
            raise _reject("package_unreadable", "the package folder cannot be read") from None
        if not stat.S_ISDIR(root_mode):
            raise _reject("package_symlink_forbidden", "the package root is not a plain folder")
        found: dict[str, bytes] = {}
        manifest_bytes: bytes | None = None
        stack: list[tuple[Path, str]] = [(root, "")]
        seen = 0
        while stack:
            folder, prefix = stack.pop()
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name)
            except OSError:
                raise _reject("package_unreadable", "a package folder cannot be read") from None
            for entry in entries:
                rel = f"{prefix}{entry.name}"
                seen += 1
                if seen > limits.max_files * 4:
                    raise _reject(
                        "package_too_many_files",
                        "the package has too many entries",
                        limit=limits.max_files,
                    )
                mode = os.lstat(entry.path).st_mode
                if stat.S_ISLNK(mode):
                    raise _reject("package_symlink_forbidden", "symlinks are not allowed", path=rel)
                if stat.S_ISDIR(mode):
                    check_path(rel, limits, directory=True)
                    stack.append((Path(entry.path), rel + "/"))
                    continue
                if not stat.S_ISREG(mode):
                    raise _reject(
                        "package_special_file_forbidden",
                        "only regular files are allowed",
                        path=rel,
                    )
                size = os.lstat(entry.path).st_size
                if size > (
                    limits.max_manifest_bytes if rel == MANIFEST_FILE else limits.max_file_bytes
                ):
                    raise _reject(
                        "package_file_too_large",
                        "a file exceeds the size limit",
                        path=rel,
                        limit=limits.max_file_bytes,
                    )
                with open(entry.path, "rb") as handle:
                    data = handle.read(limits.max_file_bytes + 1)
                if rel == MANIFEST_FILE:
                    manifest_bytes = data
                else:
                    found[rel] = data
        if manifest_bytes is None:
            raise _reject("package_manifest_missing", f"the package has no {MANIFEST_FILE}")
        return cls.create(_manifest_text(manifest_bytes), found, rules=rules, limits=limits)

    @classmethod
    def from_archive(
        cls,
        data: bytes,
        *,
        rules: Iterable[PackageRule] = (),
        limits: PackageLimits = DEFAULT_LIMITS,
    ) -> DefinitionPackage:
        """Read a zip archive as produced by :meth:`to_archive` (and nothing cleverer)."""
        manifest_bytes, files = read_archive(data, limits)
        return cls.create(_manifest_text(manifest_bytes), files, rules=rules, limits=limits)

    # -------------------------------------------------------------- export

    def to_archive(self) -> bytes:
        """A deterministic zip: sorted entries, fixed timestamps, regular-file modes.

        The manifest is written with status ``draft`` - an exported package carries no
        approval; the importing registry decides its own."""
        manifest = self.manifest.evolve(status="draft")
        entries = {MANIFEST_FILE: dump_yaml(manifest.to_data()).encode("utf-8"), **self.files}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(entries):
                info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(info, entries[path])
        return buffer.getvalue()


# ------------------------------------------------------------------- manifest


def _manifest_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _reject(
            "package_content_invalid", "the manifest is not UTF-8 text", path=MANIFEST_FILE
        ) from None


def parse_manifest(
    source: str | Mapping[str, Any] | NodeDefinition, *, limits: PackageLimits = DEFAULT_LIMITS
) -> tuple[NodeDefinition, str]:
    """The manifest and its YAML text (the text is what the secret screen reads)."""
    if isinstance(source, NodeDefinition):
        return source, dump_yaml(source.to_data())
    try:
        if isinstance(source, str):
            if len(source.encode("utf-8")) > limits.max_manifest_bytes:
                raise _reject(
                    "package_file_too_large",
                    "the manifest exceeds the size limit",
                    path=MANIFEST_FILE,
                    limit=limits.max_manifest_bytes,
                )
            try:
                data = load_yaml(source, max_bytes=limits.max_manifest_bytes)
            except DomainValidationError as exc:
                line = exc.details.get("line")
                raise _reject(
                    "package_manifest_invalid",
                    f"the manifest is not valid YAML ({exc.code})",
                    path=MANIFEST_FILE,
                    reason=exc.code,
                    **({"line": line} if isinstance(line, int) else {}),
                ) from None
            text = source
        else:
            data = dict(source)
            text = ""
        if not isinstance(data, Mapping):
            raise _reject(
                "package_manifest_invalid", "the manifest must be a mapping", path=MANIFEST_FILE
            )
        definition = NodeDefinition.parse(data)
    except DomainValidationError as exc:
        if isinstance(exc, PackageRejectedError):
            raise
        errors = list(exc.details.get("errors") or [])
        code = next((e["type"] for e in errors if e.get("type") in _SCHEMA_CODES), None)
        where = "; ".join(f"{e.get('loc') or '<root>'}: {e.get('msg')}" for e in errors[:10])
        raise _reject(
            code or "package_manifest_invalid",
            f"invalid manifest: {where or exc.code}",
            path=MANIFEST_FILE,
            errors=errors[:50],
        ) from None
    return definition, text or dump_yaml(definition.to_data())


# ------------------------------------------------------------------- file checks


def check_path(path: str, limits: PackageLimits, *, directory: bool = False) -> None:
    """Refuse anything but a plain relative path of safe segments."""
    if not path or len(path) > limits.max_path_length or "\\" in path or "\x00" in path:
        raise _reject(
            "package_path_invalid", "a path is empty, too long or malformed", path=path[:80]
        )
    if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        raise _reject("package_path_invalid", "absolute paths are not allowed", path=path[:80])
    segments = path.rstrip("/").split("/") if directory else path.split("/")
    if len(segments) > limits.max_path_depth:
        raise _reject("package_path_invalid", "a path is nested too deeply", path=path[:80])
    for segment in segments:
        if segment in {"", ".", ".."}:
            raise _reject("package_path_traversal", "path traversal is not allowed", path=path[:80])
        if not _SEGMENT.match(segment):
            raise _reject(
                "package_path_invalid", "a path segment has forbidden characters", path=path[:80]
            )


def _sniff_text(path: str, data: bytes) -> str:
    if _CONTROL.search(data.decode("latin-1")) is not None:
        raise _reject("package_content_invalid", "the file is not text", path=path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _reject("package_content_invalid", "the file is not UTF-8 text", path=path) from None
    if text.startswith("#!"):
        raise _reject("package_content_invalid", "executable scripts are not allowed", path=path)
    return text


_PNG_CHUNKS = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND"})
_PNG_OPTIONAL_ONCE = frozenset({b"tRNS", b"gAMA", b"sRGB", b"pHYs"})
_PNG_MAX_SMALL_CHUNK = 1024
"""Every chunk but IDAT is tiny (a palette is at most 768 bytes); a larger one is a payload."""
_PNG_COLOR_TYPES = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}


def check_png(path: str, data: bytes, limits: PackageLimits) -> None:
    """Confirm ``data`` is a plain, well-formed PNG within the icon limits.

    The name ``icon.png`` is never enough, and neither is a valid signature: the chunk walk
    allows only ``IHDR``, ``PLTE``, ``IDAT``, ``IEND`` and at most one each of ``tRNS``,
    ``gAMA``, ``sRGB`` and ``pHYs``. Text chunks (``tEXt``, ``zTXt``, ``iTXt``), private and
    every other chunk type are refused, so an icon cannot carry metadata, markup or a
    credential. Structure is checked too: ``IHDR`` first and valid, every CRC, ``PLTE``
    before ``IDAT``, contiguous ``IDAT``, ``IEND`` last with nothing after it, and no
    chunk but ``IDAT`` larger than 1 KiB.
    """
    if len(data) > limits.max_icon_bytes:
        raise _reject(
            "package_file_too_large",
            "the icon exceeds the size limit",
            path=path,
            limit=limits.max_icon_bytes,
        )
    if not data.startswith(_PNG_SIGNATURE):
        raise _reject("package_content_invalid", "the icon is not a PNG image", path=path)

    def bad(message: str) -> PackageRejectedError:
        return _reject("package_content_invalid", message, path=path)

    offset = len(_PNG_SIGNATURE)
    first, ended, seen_idat, idat_closed, seen_plte = True, False, False, False, False
    seen_once: set[bytes] = set()
    while offset + 12 <= len(data) and not ended:
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        kind = data[offset + 4 : offset + 8]
        if length > limits.max_icon_bytes:
            raise bad("the icon is not a complete PNG")
        body = data[offset + 8 : offset + 8 + length]
        crc = data[offset + 8 + length : offset + 12 + length]
        if len(body) != length or len(crc) != 4:
            raise bad("the icon is not a complete PNG")
        if kind not in _PNG_CHUNKS and kind not in _PNG_OPTIONAL_ONCE:
            raise _reject(
                "package_icon_chunk_forbidden",
                "the icon has a chunk type that is not allowed",
                path=path,
                chunk=kind.decode("ascii", "replace") if kind.isalpha() else "?",
            )
        if struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF) != crc:
            raise bad("the icon is corrupt")
        if kind != b"IDAT" and length > _PNG_MAX_SMALL_CHUNK:
            raise _reject(
                "package_icon_chunk_forbidden",
                "the icon has an oversize chunk",
                path=path,
                limit=_PNG_MAX_SMALL_CHUNK,
            )
        if first and kind != b"IHDR":
            raise bad("the icon is not a PNG image")
        if kind in _PNG_OPTIONAL_ONCE:
            if kind in seen_once or seen_idat:
                raise bad("the icon has a misplaced or repeated chunk")
            seen_once.add(kind)
        if kind == b"IHDR":
            if not first or length != 13:
                raise bad("the icon is not a PNG image")
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
            if depth not in _PNG_COLOR_TYPES.get(color, set()) or body[10:] != b"\x00\x00\x00":
                raise bad("the icon header is not valid")
            if not (1 <= width <= limits.max_icon_dimension) or not (
                1 <= height <= limits.max_icon_dimension
            ):
                raise _reject(
                    "package_icon_dimensions",
                    "the icon dimensions are outside the limit",
                    path=path,
                    limit=limits.max_icon_dimension,
                )
            first = False
        elif kind == b"PLTE":
            if seen_plte or seen_idat or length % 3 != 0 or not 3 <= length <= 768:
                raise bad("the icon palette is not valid")
            seen_plte = True
        elif kind == b"IDAT":
            if idat_closed:
                raise bad("the icon image data is not contiguous")
            seen_idat = True
        elif seen_idat:
            idat_closed = True
        if kind != b"IDAT" and seen_idat:
            idat_closed = True
        offset += 12 + length
        ended = kind == b"IEND"
    if first or not ended or not seen_idat or offset != len(data):
        raise bad("the icon is not a complete PNG")


def check_files(
    files: Mapping[str, bytes], limits: PackageLimits = DEFAULT_LIMITS
) -> dict[str, bytes]:
    """Validate the file set of a package (not the manifest) and return a clean copy."""
    if len(files) > limits.max_files:
        raise _reject(
            "package_too_many_files", "the package has too many files", limit=limits.max_files
        )
    clean: dict[str, bytes] = {}
    folded: set[str] = set()
    total = 0
    for path in sorted(files):
        data = files[path]
        if not isinstance(data, bytes | bytearray):
            raise _reject("package_content_invalid", "file content must be bytes", path=path[:80])
        check_path(path, limits)
        if path.casefold() in folded:
            raise _reject("package_duplicate_path", "two files share a path", path=path)
        folded.add(path.casefold())
        if path == MANIFEST_FILE:
            raise _reject("package_path_invalid", "the manifest is not a package file", path=path)
        if len(data) > limits.max_file_bytes:
            raise _reject(
                "package_file_too_large",
                "a file exceeds the size limit",
                path=path,
                limit=limits.max_file_bytes,
            )
        total += len(data)
        if total > limits.max_package_bytes:
            raise _reject(
                "package_too_large",
                "the package exceeds the size limit",
                limit=limits.max_package_bytes,
            )
        data = bytes(data)
        if path == ICON_FILE:
            check_png(path, data, limits)
        elif path == README_FILE:
            _sniff_text(path, data)
        elif path.startswith(IAC_DIR + "/"):
            suffix = Path(path).suffix.lower()
            if suffix not in ALLOWED_IAC_SUFFIXES:
                raise _reject(
                    "package_file_type_forbidden",
                    "the file type is not allowed in iac/",
                    path=path,
                    suffix=suffix,
                )
            text = _sniff_text(path, data)
            _check_structured(path, suffix, text, limits)
        else:
            raise _reject(
                "package_path_invalid",
                f"files belong in {IAC_DIR}/, or are {ICON_FILE} or {README_FILE}",
                path=path,
            )
        clean[path] = data
    return clean


def _check_structured(path: str, suffix: str, text: str, limits: PackageLimits) -> None:
    try:
        if suffix == ".json":
            load_json(text, max_bytes=limits.max_file_bytes)
        elif suffix in {".yaml", ".yml"}:
            load_yaml(text, max_bytes=limits.max_file_bytes)
    except DomainValidationError as exc:
        raise _reject(
            "package_content_invalid",
            f"the file is not valid {suffix.lstrip('.')} ({exc.code})",
            path=path,
        ) from None


# --------------------------------------------------------------------- archives


def _check_archive_member(info: zipfile.ZipInfo, limits: PackageLimits) -> bool:
    """Validate one member's metadata; True for a file, False for a (safe) directory."""
    name = info.filename
    is_dir = name.endswith("/")
    check_path(name, limits, directory=is_dir)
    if info.flag_bits & 0x1:
        raise _reject(
            "package_archive_invalid", "encrypted archive members are not allowed", path=name
        )
    mode = info.external_attr >> 16
    kind = stat.S_IFMT(mode)
    if kind == stat.S_IFLNK:
        raise _reject("package_symlink_forbidden", "symlinks are not allowed", path=name)
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise _reject("package_special_file_forbidden", "only regular files are allowed", path=name)
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise _reject("package_archive_invalid", "unsupported compression method", path=name)
    return not is_dir


def read_archive(
    data: bytes, limits: PackageLimits = DEFAULT_LIMITS
) -> tuple[bytes, dict[str, bytes]]:
    """Read a zip into ``(manifest bytes, files)``. Sizes are limited from the headers before
    anything is decompressed, and every read is capped, so a lying header or a zip bomb
    cannot exhaust memory."""
    if len(data) > limits.max_archive_bytes:
        raise _reject(
            "package_too_large",
            "the archive exceeds the size limit",
            limit=limits.max_archive_bytes,
        )
    if not data.startswith(_ZIP_MAGIC):
        raise _reject("package_archive_invalid", "the upload is not a zip archive")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError):
        raise _reject("package_archive_invalid", "the archive cannot be read") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_files * 2 + 8:
            raise _reject(
                "package_too_many_files", "the archive has too many entries", limit=limits.max_files
            )
        manifest: bytes | None = None
        files: dict[str, bytes] = {}
        declared = 0
        seen: set[str] = set()
        for info in infos:
            is_file = _check_archive_member(info, limits)
            key = info.filename.rstrip("/").casefold()
            if key in seen:
                raise _reject(
                    "package_duplicate_path", "two entries share a path", path=info.filename[:80]
                )
            seen.add(key)
            if not is_file:
                continue
            cap = (
                limits.max_manifest_bytes
                if info.filename == MANIFEST_FILE
                else limits.max_file_bytes
            )
            if info.file_size > cap:
                raise _reject(
                    "package_file_too_large",
                    "a file exceeds the size limit",
                    path=info.filename,
                    limit=cap,
                )
            declared += info.file_size
            if declared > limits.max_package_bytes:
                raise _reject(
                    "package_too_large",
                    "the package exceeds the size limit",
                    limit=limits.max_package_bytes,
                )
            try:
                with archive.open(info) as handle:
                    content = handle.read(cap + 1)
            except (
                zipfile.BadZipFile,
                NotImplementedError,
                RuntimeError,
                zlib.error,
                EOFError,
                OSError,
            ):
                raise _reject(
                    "package_archive_invalid", "an entry cannot be read", path=info.filename
                ) from None
            if len(content) > cap or len(content) != info.file_size:
                raise _reject(
                    "package_archive_invalid",
                    "an entry does not match its declared size",
                    path=info.filename,
                )
            if info.filename == MANIFEST_FILE:
                manifest = content
            else:
                files[info.filename] = content
    if manifest is None:
        raise _reject("package_manifest_missing", f"the archive has no {MANIFEST_FILE}")
    return manifest, files


# -------------------------------------------------------------------- screening

_ASSIGN = re.compile(r"""^\s*"?([A-Za-z0-9_.\-]+)"?\s*[=:]\s*(.*?)\s*,?\s*$""")
_VARIABLE = re.compile(r'^\s*variable\s+"([^"]+)"')
_REFERENCE_PREFIXES = ("var.", "local.", "data.", "module.", "${", "{{", "$(", "$var", "secret://")
_NEUTRAL_VALUES = frozenset(
    {"", "true", "false", "null", "none", "~", "{", "[", "|", ">", "{}", "[]"}
)


def _literal(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def _is_literal_secret(value: str) -> bool:
    inner = _literal(value)
    if inner.lower() in _NEUTRAL_VALUES or is_secret_ref(inner):
        return False
    return not inner.startswith(_REFERENCE_PREFIXES)


def secret_findings(path: str, text: str, *, structured: bool = True) -> list[dict[str, Any]]:
    """Locations (never values) of embedded credentials in one text file.

    Three passes: the kernel value screen over each line and the whole text (PEM blocks,
    URL passwords, ``password=`` assignments, tokens); the kernel key/value screen over
    parsed JSON and YAML (not for the manifest, whose schema may *name* a credential-like
    property); and a line screen for HCL/ini-style ``secret_key = "literal"``
    assignments and ``variable "secret_key" { default = ... }`` blocks, where a reference
    (``var.x``, ``${x}``, ``secret://...``) is fine and a literal is not.
    """
    found: dict[tuple[str, int | None], dict[str, Any]] = {}

    def add(code: str, line: int | None) -> None:
        found.setdefault((code, line), {"code": code, "path": path, "line": line})

    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        if looks_like_secret_value(line) and not _is_reference_assignment(line):
            add("secret_value_forbidden", number)
    if not found and looks_like_secret_value(text) and not _all_reference_assignments(lines):
        add("secret_value_forbidden", None)

    suffix = Path(path).suffix.lower()
    if structured and suffix in {".json", ".yaml", ".yml"}:
        try:
            data = load_json(text) if suffix == ".json" else load_yaml(text)
        except DomainValidationError:
            data = None  # structure was validated earlier; nothing more to screen
        for code, where in find_forbidden_content(data):
            if code in {"secret_requires_ref", "secret_value_forbidden"}:
                add(code, _line_of(lines, where))

    variable_secret = False
    for number, line in enumerate(lines, start=1):
        declared = _VARIABLE.match(line)
        if declared is not None:
            variable_secret = is_secret_key(declared.group(1))
        elif line.strip() == "}":
            variable_secret = False
        match = _ASSIGN.match(line)
        if match is None:
            continue
        key, value = match.group(1), match.group(2)
        short = key.rsplit(".", 1)[-1]
        if (
            is_secret_key(short) or (variable_secret and short == "default")
        ) and _is_literal_secret(value):
            add("secret_requires_ref", number)
    return [found[k] for k in sorted(found, key=lambda k: (k[1] is None, k[1] or 0, k[0]))]


def _is_reference_assignment(line: str) -> bool:
    """``password = var.x`` / ``api_key: ${API_KEY}``: a credential-named key set from a
    reference. The kernel value screen flags the shape; here it is a reference, not a secret."""
    match = _ASSIGN.match(line)
    if match is None:
        return False
    return is_secret_key(match.group(1).rsplit(".", 1)[-1]) and not _is_literal_secret(
        match.group(2)
    )


def _all_reference_assignments(lines: list[str]) -> bool:
    flagged = [line for line in lines if looks_like_secret_value(line)]
    return bool(flagged) and all(_is_reference_assignment(line) for line in flagged)


def _line_of(lines: list[str], dotted: str) -> int | None:
    leaf = dotted.rsplit(".", 1)[-1]
    for number, line in enumerate(lines, start=1):
        if leaf and leaf in line:
            return number
    return None


def screen_package(
    package: DefinitionPackage,
    *,
    rules: Iterable[PackageRule] = (),
    limits: PackageLimits = DEFAULT_LIMITS,
) -> None:
    """The submit-time screen: entry point, the secret screen over the manifest and every
    text file, then each :class:`PackageRule`. Raises ``PackageRejectedError``."""
    entry = package.manifest.engine.entry_point
    if not entry.startswith(IAC_DIR + "/") or entry not in package.files:
        raise _reject(
            "package_entry_point_missing",
            f"the engine entry point must be a file under {IAC_DIR}/ in the package",
            path=entry,
        )
    findings: list[dict[str, Any]] = []
    if package.manifest_text:
        findings.extend(secret_findings(MANIFEST_FILE, package.manifest_text, structured=False))
    for path, data in package.files.items():
        if path != ICON_FILE:
            findings.extend(secret_findings(path, data.decode("utf-8")))
    if findings:
        first = findings[0]
        raise _reject(
            "package_secret_found",
            f"an embedded credential was found in {first['path']}"
            + (f" at line {first['line']}" if first["line"] else "")
            + f" ({len(findings)} finding(s)); use a secret:// reference instead",
            findings=findings[:50],
        )
    problems: list[dict[str, Any]] = []
    for rule in rules:
        try:
            result = list(rule.check(package))
        except Exception as exc:  # a broken rule must reject, never pass
            raise _reject(
                "package_rule_error",
                f"rule {getattr(rule, 'name', '?')} failed to run",
                rule=str(getattr(rule, "name", "?")),
                error=type(exc).__name__,
            ) from exc
        for finding in result:
            message = finding.message[:300]
            if looks_like_secret_value(message):
                message = "<redacted>"
            problems.append(
                {
                    "rule": str(getattr(rule, "name", "?")),
                    "code": finding.code,
                    "path": finding.path,
                    "message": message,
                }
            )
    if problems:
        raise _reject(
            "package_rule_failed",
            f"{len(problems)} package rule finding(s): "
            + "; ".join(f"{p['rule']}/{p['code']}" for p in problems[:5]),
            findings=problems[:50],
        )
    _ = limits
