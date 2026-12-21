"""Custom Node DefinitionPackage builder and OS customization metadata extractor.

Turns a user-authored Custom Node specification (with Option 1 Pre-Script, Option 2 AI Agent,
or no OS customization) into a real, screened :class:`DefinitionPackage` registered through
:class:`DefinitionRegistry` so it obeys safety invariants 10 and 11.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from typing import Any

from cyberrange.catalog.definition_store import DefinitionRecord
from cyberrange.catalog.package import ICON_FILE, README_FILE, DefinitionPackage
from cyberrange.catalog.registry import DefinitionRegistry
from cyberrange.domain import Principal, dump_yaml
from cyberrange.os_customization.models import (
    OS_CUSTOMIZATION_FILE,
    GuestOsFamily,
    OsCustomizationMode,
    OsCustomizationSpec,
    OsCustomizationSummary,
)
from cyberrange.os_customization.screening import parse_os_customization_yaml

_CATEGORY_COLORS: dict[str, tuple[int, int, int]] = {
    "compute": (37, 99, 235),
    "security": (185, 28, 28),
    "network": (15, 118, 110),
    "endpoints": (124, 58, 237),
    "custom": (217, 119, 6),
}


def _solid_png(rgb: tuple[int, int, int], size: int = 32) -> bytes:
    """Deterministic RGB PNG icon matching starter definitions (zero external deps)."""
    r, g, b = rgb
    row = b"\x00" + bytes((r, g, b)) * size
    raw = zlib.compress(row * size, level=9)

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


def build_custom_node_manifest_and_files(
    *,
    definition_id: str,
    version: str,
    display_name: str,
    category: str,
    kind: str,
    description: str,
    base_image: str,
    os_family: GuestOsFamily,
    vcpu: int,
    memory_mb: int,
    storage_gb: int,
    ports: Sequence[dict[str, str]],
    customization: OsCustomizationSpec,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build manifest dict and package files for registering a Custom Node Definition."""
    port_list = list(ports) or [
        {"id": "mgmt", "type": "management", "description": "Management interface"},
        {"id": "eth0", "type": "data", "description": "Primary lab interface"},
    ]
    manifest: dict[str, Any] = {
        "id": definition_id,
        "version": version,
        "display_name": display_name,
        "category": category,
        "kind": kind,
        "description": description,
        "ports": port_list,
        "parameter_schema": {
            "type": "object",
            "properties": {
                "hostname": {
                    "type": "string",
                    "format": "hostname",
                    "title": "Host name",
                    "default": f"{definition_id}.range.internal",
                },
                "template": {
                    "type": "string",
                    "title": "Base OS template / image",
                    "minLength": 1,
                    "maxLength": 120,
                    "default": base_image,
                },
                "vcpu": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 64,
                    "default": vcpu,
                },
                "memory_mb": {
                    "type": "integer",
                    "minimum": 256,
                    "maximum": 262144,
                    "default": memory_mb,
                },
            },
            "required": ["hostname"],
            "additionalProperties": False,
        },
        "default_resources": {
            "vcpu": vcpu,
            "memory_mb": memory_mb,
            "storage_gb": storage_gb,
        },
        "health_checks": [
            {"name": "reachable", "kind": "icmp"},
            {"name": "agent", "kind": "agent"},
        ],
        "engine": {
            "name": "simulated",
            "entry_point": "iac/main.sim.yaml",
            "inputs": ["hostname", "memory_mb", "template", "vcpu"],
            "outputs": ["console_reference", "credential_reference", "management_address"],
        },
    }

    sim_doc: dict[str, Any] = {
        "engine": "simulated",
        "node_kind": kind,
        "base_image": base_image,
        "os_family": os_family.value,
        "os_customization_mode": customization.mode.value,
        "creates": [
            {
                "resource": definition_id,
                "kind": kind,
                "ports": [p["id"] for p in port_list],
            }
        ],
        "outputs": ["console_reference", "credential_reference", "management_address"],
    }

    mode_label = {
        OsCustomizationMode.NONE: "None (base image only)",
        OsCustomizationMode.PRE_SCRIPT: (
            f"Option 1: Pre-Script ({customization.pre_script.interpreter.value})"
            if customization.pre_script
            else "Option 1: Pre-Script"
        ),
        OsCustomizationMode.AI_AGENT: (
            f"Option 2: AI Agent ({customization.ai_agent.model_hint})"
            if customization.ai_agent
            else "Option 2: AI Agent"
        ),
    }[customization.mode]

    readme = (
        f"# {display_name}\n\n"
        f"{description}\n\n"
        f"- **Node ID:** `{definition_id}` v{version}\n"
        f"- **Base Image:** `{base_image}` ({os_family.value})\n"
        f"- **In-OS Customization:** {mode_label}\n"
    )

    color = _CATEGORY_COLORS.get(category, _CATEGORY_COLORS["custom"])
    files: dict[str, bytes] = {
        "iac/main.sim.yaml": dump_yaml(sim_doc).encode("utf-8"),
        ICON_FILE: _solid_png(color),
        README_FILE: readme.encode("utf-8"),
    }
    if customization.mode is not OsCustomizationMode.NONE:
        files[OS_CUSTOMIZATION_FILE] = dump_yaml(customization.to_data()).encode("utf-8")
    return manifest, files


def extract_os_customization(package: DefinitionPackage) -> OsCustomizationSpec | None:
    """Read and validate ``iac/os-customization.yaml`` from a verified ``DefinitionPackage``."""
    raw = package.files.get(OS_CUSTOMIZATION_FILE)
    if raw is None:
        return None
    return parse_os_customization_yaml(raw)


def read_customization_from_registry(
    registry: DefinitionRegistry,
    record: DefinitionRecord,
) -> OsCustomizationSpec | None:
    """Internal helper reading ``iac/os-customization.yaml`` directly from the store."""
    if not any(f.path == OS_CUSTOMIZATION_FILE for f in record.files):
        return None
    try:
        raw = registry._store.read_file(record.id, OS_CUSTOMIZATION_FILE)
    except Exception:
        return None
    try:
        return parse_os_customization_yaml(raw)
    except Exception:
        return None


def summarize_record_customization(
    registry: DefinitionRegistry,
    record: DefinitionRecord,
) -> OsCustomizationSummary:
    """Return a secret-free public :class:`OsCustomizationSummary` for a definition record."""
    spec = read_customization_from_registry(registry, record)
    if spec is None:
        return OsCustomizationSummary(mode=OsCustomizationMode.NONE)
    return spec.summary()


def detail_record_customization(
    registry: DefinitionRegistry,
    principal: Principal,
    record: DefinitionRecord,
) -> dict[str, Any]:
    """Return customization summary plus full spec only when caller holds manage/approve rights."""
    spec = read_customization_from_registry(registry, record)
    if spec is None:
        return {
            "summary": OsCustomizationSummary(mode=OsCustomizationMode.NONE).to_data(),
            "spec": None,
        }
    can_inspect = registry.can_manage(principal) or registry.can_approve(principal)
    return {
        "summary": spec.summary().to_data(),
        "spec": spec.to_data() if can_inspect else None,
    }
