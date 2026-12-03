"""The built-in connection types (task T46): what each kind of saved connection needs.

Types are declared by adapter capability manifests (``CapabilityManifest.connection``); these
are the declarations of the platform's own families: the simulated provider (what the mock
adapters declare), vCenter, a container host, a VPN gateway and a Git source. The live
adapters' manifests (``providers/esxi``, the IaC runner, the WireGuard gateway) reuse them so
a type is defined once. All settings are non-secret; the credential is a ``secret://``
reference held beside them.
"""

from __future__ import annotations

from cyberrange.adapters.connection import (
    ConnectionRequirement,
    SettingKind,
    SettingSpec,
)

_ENDPOINT = SettingSpec(
    name="endpoint",
    required=True,
    is_endpoint=True,
    description="host or host:port of the external system (no scheme, path or user info).",
)

SIMULATED = ConnectionRequirement(
    connection_type="simulated",
    label="Simulated provider",
    description="The in-memory mock provider; outcomes are chosen by the 'simulate' setting.",
    settings=(
        _ENDPOINT.evolve(default="mock.invalid"),
        SettingSpec(
            name="simulate",
            default="healthy",
            choices=(
                "healthy",
                "degraded",
                "down",
                "unreachable",
                "timeout",
                "tls_failure",
                "auth_failure",
            ),
            description="Which probe outcome the simulation produces.",
        ),
        SettingSpec(
            name="latency_ms", kind=SettingKind.INTEGER, default=3, minimum=0, maximum=60000
        ),
    ),
    requires_credential=False,
    required=False,
)

VCENTER = ConnectionRequirement(
    connection_type="vcenter",
    label="VMware vCenter",
    description="A vCenter server with distributed switches (amendment A1).",
    settings=(
        _ENDPOINT,
        SettingSpec(name="username", required=True, max_length=120, description="Service account."),
        SettingSpec(name="datacenter", max_length=120),
        SettingSpec(name="vds", max_length=120, description="Distributed switch name."),
    ),
)

CONTAINER_HOST = ConnectionRequirement(
    connection_type="container_host",
    label="Container host",
    description="A Docker Compose capable host.",
    settings=(
        _ENDPOINT,
        SettingSpec(name="username", max_length=120),
        SettingSpec(name="runtime", default="docker", choices=("docker", "podman"), max_length=20),
    ),
)

VPN_GATEWAY = ConnectionRequirement(
    connection_type="vpn_gateway",
    label="VPN gateway",
    description="A WireGuard gateway the platform administers (decision D16).",
    settings=(
        _ENDPOINT,
        SettingSpec(name="interface", default="wg0", pattern=r"[A-Za-z0-9_-]{1,15}"),
        SettingSpec(name="client_pool", max_length=64, description="CIDR of client addresses."),
    ),
)

GIT_SOURCE = ConnectionRequirement(
    connection_type="git_source",
    label="Git source",
    description="A Git host scenarios and node definitions may be imported from.",
    settings=(
        _ENDPOINT,
        SettingSpec(name="repository", required=True, pattern=r"[A-Za-z0-9._/-]{1,150}"),
        SettingSpec(name="branch", default="main", pattern=r"[A-Za-z0-9._/-]{1,100}"),
    ),
)

BUILTIN_CONNECTION_TYPES: tuple[ConnectionRequirement, ...] = (
    SIMULATED,
    VCENTER,
    CONTAINER_HOST,
    VPN_GATEWAY,
    GIT_SOURCE,
)
