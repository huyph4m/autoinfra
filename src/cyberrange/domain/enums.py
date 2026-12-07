"""Shared vocabulary (plan §3, §4.1, §4.2, §4.4, §6.2, §7, §8.1, §9, §11).

All enums are ``StrEnum`` so they serialise as their lowercase value.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self


class Plane(StrEnum):
    """Architecture planes / security zones (plan §3, §11 isolation)."""

    MANAGEMENT = "management"
    CONTROL = "control"
    LAB_DATA = "lab_data"
    ACCESS = "access"
    EVIDENCE = "evidence"
    EXTERNAL_POC = "external_poc"


class NodeType(StrEnum):
    """What a node *is* (plan §4.1 palette)."""

    VM = "vm"
    CONTAINER = "container"
    NETWORK = "network"
    """A virtual L2 segment / VLAN / VRF that several ports attach to."""
    ROUTER = "router"
    SWITCH = "switch"
    SECURITY_APPLIANCE = "security_appliance"
    TRAFFIC_SOURCE = "traffic_source"
    TARGET_WORKLOAD = "target_workload"
    SENSOR = "sensor"
    COLLECTOR = "collector"
    ACCESS_GATEWAY = "access_gateway"
    JUMP_HOST = "jump_host"
    DATABASE = "database"
    ENDPOINT = "endpoint"
    EXTERNAL_ENCLAVE = "external_enclave"


class NodeRole(StrEnum):
    """What a node *does* in a test (plan §4.2: lets the compiler tell them apart)."""

    GENERATOR = "generator"
    TRAFFIC_SINK = "traffic_sink"
    INLINE_DUT = "inline_dut"
    PASSIVE_SENSOR = "passive_sensor"
    ENDPOINT = "endpoint"
    APPLICATION = "application"
    DATABASE = "database"
    JUMP_HOST = "jump_host"
    COLLECTOR = "collector"
    ACCESS_GATEWAY = "access_gateway"
    CONTROLLER = "controller"
    """Emulation controller or product management console (e.g. Caldera, EDR console)."""
    FORWARDING = "forwarding"
    """Range infrastructure that forwards traffic (routers, switches, segments)."""
    EXTERNAL_ENCLAVE = "external_enclave"


class LinkType(StrEnum):
    """Typed links (plan §4.1)."""

    L2_SEGMENT = "l2_segment"
    ROUTED = "routed"
    INLINE_FORWARDING = "inline_forwarding"
    TAP_MIRROR = "tap_mirror"
    OOB_MANAGEMENT = "oob_management"
    ENCRYPTED_SITE_TO_SITE = "encrypted_site_to_site"


class PortType(StrEnum):
    """Typed ports (plan §4.1). Link/port compatibility rules live in ``topology`` (T04)."""

    DATA = "data"
    """Lab-data forwarding interface."""
    MANAGEMENT = "management"
    """Out-of-band management interface."""
    MIRROR = "mirror"
    """Receives or emits mirrored copies (SPAN/TAP); never forwards."""
    TUNNEL = "tunnel"
    """Encrypted site-to-site tunnel endpoint."""
    ACCESS = "access"
    """User access (VPN/jump host) interface."""
    TELEMETRY = "telemetry"
    """Evidence/telemetry export interface."""


class ControlClass(StrEnum):
    """Security-control classes evaluated by the range (plan §7)."""

    IDS = "ids"
    IPS = "ips"
    FIREWALL_NGFW = "firewall_ngfw"
    DATABASE_FIREWALL = "database_firewall"
    EDR = "edr"


_SAFETY_RANK = {
    "standard_training": 0,
    "controlled_validation": 1,
    "live_fire_poc": 2,
    "prohibited": 3,
}


class SafetyClass(StrEnum):
    """Scenario safety classification (plan §11), ordered by risk.

    ``SafetyClass.STANDARD_TRAINING < SafetyClass.PROHIBITED``; ``max()`` over a set of
    classes gives the most restrictive one.
    """

    STANDARD_TRAINING = "standard_training"
    CONTROLLED_VALIDATION = "controlled_validation"
    LIVE_FIRE_POC = "live_fire_poc"
    PROHIBITED = "prohibited"

    @property
    def rank(self) -> int:
        return _SAFETY_RANK[self.value]

    def _check(self, other: object) -> SafetyClass:
        if not isinstance(other, SafetyClass):
            raise TypeError(f"cannot order SafetyClass against {type(other).__name__}")
        return other

    def __lt__(self, other: object) -> bool:
        return self.rank < self._check(other).rank

    def __le__(self, other: object) -> bool:
        return self.rank <= self._check(other).rank

    def __gt__(self, other: object) -> bool:
        return self.rank > self._check(other).rank

    def __ge__(self, other: object) -> bool:
        return self.rank >= self._check(other).rank

    @classmethod
    def most_restrictive(cls, classes: list[Self] | tuple[Self, ...]) -> Self:
        if not classes:
            raise ValueError("at least one safety class is required")
        return max(classes)


class Role(StrEnum):
    """Platform roles (plan §8.1) plus the approver roles named in §11."""

    TRAINEE = "trainee"
    TRAINER = "trainer"
    EVALUATOR = "evaluator"
    VENDOR_OPERATOR = "vendor_operator"
    RANGE_OPERATOR = "range_operator"
    TENANT_ADMIN = "tenant_admin"
    AUDITOR = "auditor"
    TEMPLATE_OWNER = "template_owner"
    TEST_OWNER = "test_owner"
    SECURITY_APPROVER = "security_approver"
    NETWORK_APPROVER = "network_approver"


class EvidenceValidity(StrEnum):
    """Evidence qualification of a phase or run (plan §6.2 step 6, §9)."""

    VALID = "valid"
    INVALID = "invalid"
    PARTIAL = "partial"
    FAILED = "failed"


class ApprovalStatus(StrEnum):
    """Approval state of a reservation, revision, charter or manifest."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    REVOKED = "revoked"


class AdapterFamily(StrEnum):
    """Adapter families (plan §4.4)."""

    COMPUTE = "compute"
    NETWORK = "network"
    PHYSICAL_LAB = "physical_lab"
    ACCESS = "access"
    TRAFFIC_ATTACK = "traffic_attack"
    TELEMETRY = "telemetry"


class RunPhase(StrEnum):
    """Run timeline phases, in execution order (plan §6.2 step 5)."""

    HEALTH_CHECK = "health_check"
    BASELINE = "baseline"
    STIMULUS = "stimulus"
    RECOVERY = "recovery"
    COOLDOWN = "cooldown"

    @property
    def order(self) -> int:
        return _PHASE_ORDER.index(self)


_PHASE_ORDER = list(RunPhase)


class ResourceKind(StrEnum):
    """Exclusively lockable resources (plan §4.2 reservation)."""

    PHYSICAL_DUT = "physical_dut"
    GENERATOR_PORT = "generator_port"
    LICENSE = "license"
    APPLIANCE_INTERFACE = "appliance_interface"


class AccessKind(StrEnum):
    """Kinds of access grant (plan §8)."""

    USER_VPN = "user_vpn"
    JUMP_HOST = "jump_host"
    SITE_TO_SITE = "site_to_site"
    VENDOR_MANAGEMENT = "vendor_management"


class VpnProtocol(StrEnum):
    WIREGUARD = "wireguard"
    OPENVPN = "openvpn"


class TransportProtocol(StrEnum):
    TCP = "tcp"
    UDP = "udp"
    ICMP = "icmp"
    ANY = "any"


class PrincipalKind(StrEnum):
    USER = "user"
    SERVICE = "service"


class Visibility(StrEnum):
    """Who can see a scenario, definition, library entry or connection (T39, D7/D9)."""

    PRIVATE = "private"
    """Only the owner."""
    SHARED = "shared"
    """The owner and the identities it was explicitly shared with."""
    TENANT = "tenant"
    """Every member of the owning tenant."""
    PLATFORM = "platform"
    """Every authenticated identity on the platform."""


class HealthStatus(StrEnum):
    """Observed health of a node, instance, integration or connection."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


class KnowledgeKind(StrEnum):
    """Kind of Knowledge Center entry (amendment A4.6, T68)."""

    SCENARIO = "scenario"
    BLOG = "blog"
    PRESENTATION = "presentation"
    VIDEO_DEMO = "video_demo"


class SettingApply(StrEnum):
    """When a platform setting change takes effect (amendment A4.2, T68)."""

    LIVE = "live"
    RESTART = "restart"
    DEPLOYMENT = "deployment"
