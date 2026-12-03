"""The eight starter node definitions, built in code as ordinary packages.

Switch, router, firewall, WAF, proxy, VM, Docker container and workstation. Each is a real
:class:`DefinitionPackage`: a manifest (ports, parameter schema, category, health checks,
default resources, engine descriptor), an ``iac/main.sim.yaml`` for the **simulated** engine
(declarative metadata - what the node would create and which outputs it yields; nothing
runs), a generated PNG icon and a readme. They go through exactly the screening a user's
package does, and :func:`install_starters` registers them in the platform scope approved by
a second identity.

Node kind mapping (docs/domain.md): firewall, WAF and proxy are ``security_appliance``,
workstation is ``endpoint``, VM is ``vm`` and the Docker container is ``container``.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Any

from cyberrange.catalog.package import ICON_FILE, README_FILE, DefinitionPackage
from cyberrange.catalog.registry import DefinitionRegistry
from cyberrange.domain import dump_yaml

SIMULATED_ENGINE = "simulated"
SIMULATED_ENTRY_POINT = "iac/main.sim.yaml"
STARTER_VERSION = "1.0.0"
STARTER_AUTHOR = "platform-bootstrap"
STARTER_APPROVER = "platform-bootstrap-approver"
STARTER_IDS = (
    "docker-container",
    "firewall",
    "proxy",
    "router",
    "switch",
    "vm",
    "waf",
    "workstation",
)

_OUTPUTS = ("console_reference", "credential_reference", "management_address")


@dataclass(frozen=True)
class _Spec:
    id: str
    name: str
    category: str
    kind: str
    description: str
    ports: tuple[tuple[str, str], ...]
    properties: dict[str, dict[str, Any]]
    required: tuple[str, ...]
    health: tuple[dict[str, Any], ...]
    resources: dict[str, int]
    color: tuple[int, int, int]


def _hostname() -> dict[str, Any]:
    return {"type": "string", "format": "hostname", "title": "Host name"}


_SPECS: tuple[_Spec, ...] = (
    _Spec(
        "switch",
        "Switch",
        "network",
        "switch",
        "Virtual layer-2 switch with a management port and data ports.",
        (
            ("mgmt", "management"),
            ("eth0", "data"),
            ("eth1", "data"),
            ("eth2", "data"),
            ("mirror0", "mirror"),
        ),
        {
            "hostname": _hostname(),
            "mtu": {"type": "integer", "minimum": 576, "maximum": 9216, "default": 1500},
            "spanning_tree": {"type": "boolean", "default": True},
        },
        ("hostname",),
        (
            {"name": "reachable", "kind": "icmp"},
            {"name": "management_tcp", "kind": "tcp", "port": 22},
        ),
        {"vcpu": 1, "memory_mb": 1024, "storage_gb": 4},
        (46, 134, 193),
    ),
    _Spec(
        "router",
        "Router",
        "network",
        "router",
        "Virtual router with a management port and routed data ports.",
        (("mgmt", "management"), ("eth0", "data"), ("eth1", "data"), ("eth2", "data")),
        {
            "hostname": _hostname(),
            "forwarding": {"type": "boolean", "default": True},
            "routing_protocol": {
                "type": "string",
                "enum": ["static", "ospf", "bgp"],
                "default": "static",
            },
        },
        ("hostname",),
        (
            {"name": "reachable", "kind": "icmp"},
            {"name": "management_tcp", "kind": "tcp", "port": 22},
        ),
        {"vcpu": 2, "memory_mb": 2048, "storage_gb": 8},
        (39, 174, 96),
    ),
    _Spec(
        "firewall",
        "Firewall",
        "security",
        "security_appliance",
        "Stateful firewall appliance with inside and outside data ports.",
        (("mgmt", "management"), ("inside", "data"), ("outside", "data"), ("mirror0", "mirror")),
        {
            "hostname": _hostname(),
            "default_action": {"type": "string", "enum": ["deny", "allow"], "default": "deny"},
            "policy_name": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "pattern": "^[a-z][a-z0-9_-]*$",
            },
        },
        ("hostname",),
        (
            {"name": "reachable", "kind": "icmp"},
            {"name": "management_tcp", "kind": "tcp", "port": 443},
        ),
        {"vcpu": 2, "memory_mb": 4096, "storage_gb": 20},
        (192, 57, 43),
    ),
    _Spec(
        "waf",
        "Web application firewall",
        "security",
        "security_appliance",
        "Web application firewall that fronts an HTTP application.",
        (("mgmt", "management"), ("frontend", "data"), ("backend", "data")),
        {
            "hostname": _hostname(),
            "mode": {"type": "string", "enum": ["detect", "block"], "default": "detect"},
            "upstream_port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 8080},
        },
        ("hostname",),
        (
            {"name": "reachable", "kind": "icmp"},
            {"name": "frontend_http", "kind": "http", "port": 443, "path": "/health"},
        ),
        {"vcpu": 2, "memory_mb": 4096, "storage_gb": 20},
        (211, 84, 0),
    ),
    _Spec(
        "proxy",
        "Proxy",
        "security",
        "security_appliance",
        "Forward or reverse proxy appliance between a client and an upstream network.",
        (("mgmt", "management"), ("client", "data"), ("upstream", "data")),
        {
            "hostname": _hostname(),
            "mode": {"type": "string", "enum": ["forward", "reverse"], "default": "forward"},
            "listen_port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 3128},
        },
        ("hostname",),
        ({"name": "reachable", "kind": "icmp"}, {"name": "listener", "kind": "tcp", "port": 3128}),
        {"vcpu": 1, "memory_mb": 2048, "storage_gb": 10},
        (142, 68, 173),
    ),
    _Spec(
        "vm",
        "Virtual machine",
        "compute",
        "vm",
        "General-purpose virtual machine created from a template image.",
        (("mgmt", "management"), ("eth0", "data"), ("eth1", "data")),
        {
            "hostname": _hostname(),
            "template": {"type": "string", "minLength": 1, "maxLength": 100},
            "vcpu": {"type": "integer", "minimum": 1, "maximum": 64, "default": 2},
            "memory_mb": {"type": "integer", "minimum": 256, "maximum": 262144, "default": 2048},
        },
        ("hostname", "template"),
        ({"name": "reachable", "kind": "icmp"}, {"name": "agent", "kind": "agent"}),
        {"vcpu": 2, "memory_mb": 2048, "storage_gb": 20},
        (52, 73, 94),
    ),
    _Spec(
        "docker-container",
        "Docker container",
        "compute",
        "container",
        "Container run by Docker Compose from a named image.",
        (("mgmt", "management"), ("eth0", "data")),
        {
            "image": {"type": "string", "minLength": 1, "maxLength": 200},
            "tag": {"type": "string", "minLength": 1, "maxLength": 128, "default": "latest"},
            "published_ports": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1, "maximum": 65535},
                "maxItems": 16,
            },
        },
        ("image",),
        ({"name": "running", "kind": "adapter"},),
        {"vcpu": 1, "memory_mb": 512, "storage_gb": 2},
        (22, 160, 133),
    ),
    _Spec(
        "workstation",
        "Workstation",
        "endpoints",
        "endpoint",
        "User workstation endpoint (Linux or Windows) for trainees and tests.",
        (("mgmt", "management"), ("eth0", "data")),
        {
            "hostname": _hostname(),
            "os_family": {"type": "string", "enum": ["linux", "windows"], "default": "linux"},
            "desktop": {"type": "boolean", "default": True},
        },
        ("hostname",),
        ({"name": "reachable", "kind": "icmp"}, {"name": "agent", "kind": "agent"}),
        {"vcpu": 2, "memory_mb": 4096, "storage_gb": 40},
        (127, 140, 141),
    ),
)


def make_icon(color: tuple[int, int, int], pattern: int, size: int = 32) -> bytes:
    """A small deterministic PNG: a coloured tile with a pattern-dependent inner block."""
    rows = bytearray()
    margin = 4 + (pattern % 4) * 2
    for y in range(size):
        rows.append(0)
        for x in range(size):
            border = x < 2 or y < 2 or x >= size - 2 or y >= size - 2
            inner = margin <= x < size - margin and margin <= y < size - margin
            if border:
                px = (255, 255, 255)
            elif inner and (x + y + pattern) % 4 != 0:
                px = (255, 255, 255) if (x // 4 + y // 4 + pattern) % 2 else color
            else:
                px = color
            rows.extend(px)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def _package(index: int, spec: _Spec) -> DefinitionPackage:
    manifest = {
        "id": spec.id,
        "version": STARTER_VERSION,
        "display_name": spec.name,
        "category": spec.category,
        "kind": spec.kind,
        "description": spec.description,
        "ports": [{"id": pid, "type": ptype} for pid, ptype in spec.ports],
        "parameter_schema": {
            "type": "object",
            "properties": spec.properties,
            "required": list(spec.required),
            "additionalProperties": False,
        },
        "default_resources": spec.resources,
        "health_checks": list(spec.health),
        "engine": {
            "name": SIMULATED_ENGINE,
            "entry_point": SIMULATED_ENTRY_POINT,
            "inputs": sorted(spec.properties),
            "outputs": list(_OUTPUTS),
        },
    }
    iac = dump_yaml(
        {
            "engine": SIMULATED_ENGINE,
            "node_kind": spec.kind,
            "creates": [{"resource": spec.id, "ports": [pid for pid, _ in spec.ports]}],
            "outputs": list(_OUTPUTS),
        }
    )
    readme = (
        f"# {spec.name}\n\n{spec.description}\n\n"
        "Starter definition for the simulated engine: it declares the node's ports, "
        "parameters and outputs and creates nothing on real infrastructure.\n"
    )
    return DefinitionPackage.create(
        manifest,
        {
            SIMULATED_ENTRY_POINT: iac.encode("utf-8"),
            ICON_FILE: make_icon(spec.color, index),
            README_FILE: readme.encode("utf-8"),
        },
    )


def starter_packages() -> tuple[DefinitionPackage, ...]:
    """The eight starter packages, sorted by definition ID."""
    ordered = sorted(_SPECS, key=lambda s: s.id)
    return tuple(_package(i, spec) for i, spec in enumerate(ordered))


def install_starters(registry: DefinitionRegistry) -> tuple[str, ...]:
    """Register and approve the starters in the platform scope (idempotent). Returns the
    definition IDs installed."""
    records = registry.install_builtin(
        starter_packages(), author=STARTER_AUTHOR, approver=STARTER_APPROVER
    )
    return tuple(r.definition_id for r in records)
