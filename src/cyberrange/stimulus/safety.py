"""Shared stimulus safety layer (plan §5.2, §9 generator-violation behaviour, §10.3).

Every stimulus adapter runs each request through this layer *before* it starts anything:

* **Budgets** -- a request whose rate, duration or volume exceeds the adapter's safety
  limits (or the accepted input ranges of its manifest) is rejected before start.
* **Target ownership** -- a target must be a node of the reserved topology flagged
  ``range_owned`` (a ``range_node`` row of the call's reservation). A target that is not
  in the reservation, not range-owned, or that reaches outside the range is rejected.
* **Egress** -- only ``lab_data`` is an allowed target plane; a target marked external, or on
  a missing/unknown/other plane, is an egress violation. A node of another tenant is rejected.
* **OS prerequisites** -- an endpoint-action technique whose OS prerequisite the target
  does not meet is rejected.

Everything fails closed (invariant 1): unknown or missing input is a rejection, never a
default allow. No code here opens a socket, resolves a host or reaches real infrastructure
-- the "targets" are rows of the simulated backend's provider-truth inventory.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from cyberrange.adapters import AdapterRejectedError
from cyberrange.adapters.backend import ProviderInventory
from cyberrange.adapters.model import ProviderResource
from cyberrange.domain import RunLimits

# -- stimulus-specific error codes (declared in every stimulus manifest) --------------

RATE_BUDGET_EXCEEDED = "rate_budget_exceeded"
DURATION_BUDGET_EXCEEDED = "duration_budget_exceeded"
VOLUME_BUDGET_EXCEEDED = "volume_budget_exceeded"
TARGET_NOT_FOUND = "target_not_found"
TARGET_NOT_RANGE_OWNED = "target_not_range_owned"
EGRESS_DENIED = "egress_denied"
OS_PREREQUISITE_UNMET = "os_prerequisite_unmet"
TECHNIQUE_NOT_APPROVED = "technique_not_approved"
ADVERSARY_NOT_APPROVED = "adversary_not_approved"
PLANNER_NOT_APPROVED = "planner_not_approved"
PROFILE_NOT_APPROVED = "profile_not_approved"
SNAPSHOT_REQUIRED = "snapshot_required"
ENGINE_NOT_CONFIGURED = "engine_not_configured"
ENGINE_NOT_RUNNING = "engine_not_running"
ENGINE_BUSY = "engine_busy"
INVALID_STREAM_SPEC = "invalid_stream_spec"
TARGET_TENANT_MISMATCH = "target_tenant_mismatch"
INVALID_CONFIG = "invalid_config"

STIMULUS_ERROR_CODES: tuple[str, ...] = (
    RATE_BUDGET_EXCEEDED,
    DURATION_BUDGET_EXCEEDED,
    VOLUME_BUDGET_EXCEEDED,
    TARGET_NOT_FOUND,
    TARGET_NOT_RANGE_OWNED,
    EGRESS_DENIED,
    OS_PREREQUISITE_UNMET,
    TECHNIQUE_NOT_APPROVED,
    ADVERSARY_NOT_APPROVED,
    PLANNER_NOT_APPROVED,
    PROFILE_NOT_APPROVED,
    SNAPSHOT_REQUIRED,
    ENGINE_NOT_CONFIGURED,
    ENGINE_NOT_RUNNING,
    ENGINE_BUSY,
    INVALID_STREAM_SPEC,
    TARGET_TENANT_MISMATCH,
    INVALID_CONFIG,
)

RANGE_NODE_KIND = "range_node"
"""Backend inventory kind for a topology node a stimulus run may target."""

ALLOWED_TARGET_PLANES = frozenset({"lab_data"})
"""The only plane a stimulus may act on (allow-list; plane separation, invariant 6)."""


def require_int(value: Any, name: str, code: str) -> int:
    """A non-negative integer budget value, or a rejection (fail closed)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AdapterRejectedError(
            f"{name} must be a non-negative integer", code=code, details={"parameter": name}
        )
    return value


def enforce_rate(rate_pps: Any, limits: RunLimits, accepted: tuple[int, int] | None) -> int:
    value = require_int(rate_pps, "rate_pps", RATE_BUDGET_EXCEEDED)
    ceiling = limits.max_rate_pps
    if ceiling is not None and value > ceiling:
        raise AdapterRejectedError(
            "requested packet rate exceeds the adapter's rate budget",
            code=RATE_BUDGET_EXCEEDED,
            details={"requested": value, "budget": ceiling},
        )
    if accepted is not None and not (accepted[0] <= value <= accepted[1]):
        raise AdapterRejectedError(
            "requested packet rate is outside the accepted range",
            code=RATE_BUDGET_EXCEEDED,
            details={"requested": value, "min": accepted[0], "max": accepted[1]},
        )
    return value


def enforce_duration(
    duration_seconds: Any, limits: RunLimits, accepted: tuple[int, int] | None
) -> int:
    value = require_int(duration_seconds, "duration_seconds", DURATION_BUDGET_EXCEEDED)
    if value == 0:
        raise AdapterRejectedError(
            "a stimulus must have a bounded, positive duration",
            code=DURATION_BUDGET_EXCEEDED,
            details={"requested": value},
        )
    if value > limits.max_duration_seconds:
        raise AdapterRejectedError(
            "requested duration exceeds the adapter's duration budget",
            code=DURATION_BUDGET_EXCEEDED,
            details={"requested": value, "budget": limits.max_duration_seconds},
        )
    if accepted is not None and not (accepted[0] <= value <= accepted[1]):
        raise AdapterRejectedError(
            "requested duration is outside the accepted range",
            code=DURATION_BUDGET_EXCEEDED,
            details={"requested": value, "min": accepted[0], "max": accepted[1]},
        )
    return value


def enforce_volume(volume_bytes: Any, limits: RunLimits) -> int:
    value = require_int(volume_bytes, "volume_bytes", VOLUME_BUDGET_EXCEEDED)
    ceiling = limits.max_volume_bytes
    if ceiling is not None and value > ceiling:
        raise AdapterRejectedError(
            "requested volume exceeds the adapter's volume budget",
            code=VOLUME_BUDGET_EXCEEDED,
            details={"requested": value, "budget": ceiling},
        )
    return value


def enforce_implied_volume(implied_bytes: int, requested: int | None, limits: RunLimits) -> None:
    """Reject a run whose implied volume exceeds the requested budget or the ceiling."""
    bounds = ((requested, "requested volume budget"), (limits.max_volume_bytes, "ceiling"))
    for bound, what in bounds:
        if bound is not None and implied_bytes > bound:
            raise AdapterRejectedError(
                f"the volume implied by rate x duration x frame size exceeds the {what}",
                code=VOLUME_BUDGET_EXCEEDED,
                details={"implied_bytes": implied_bytes, "budget": bound},
            )


def resolve_target(
    mock: ProviderInventory, reservation_id: str, name: str, tenant: str
) -> ProviderResource:
    """The range-owned lab-data topology node named ``name`` in ``reservation_id``.

    Rejects (fail closed) when the node is not in the reservation, belongs to another (or
    no) tenant, is not flagged ``range_owned``, is marked external, or is not on the
    ``lab_data`` plane (a missing or unknown plane is an egress violation).
    """
    node = mock.by_name(reservation_id, name, (RANGE_NODE_KIND,))
    if node is None:
        raise AdapterRejectedError(
            "target is not a node of the reserved topology",
            code=TARGET_NOT_FOUND,
            details={"target": name},
        )
    if node.tenant != tenant:
        raise AdapterRejectedError(
            "target belongs to a different tenant than the caller",
            code=TARGET_TENANT_MISMATCH,
            details={"target": name},
        )
    if node.attributes.get("range_owned") is not True:
        raise AdapterRejectedError(
            "target is not flagged range-owned",
            code=TARGET_NOT_RANGE_OWNED,
            details={"target": name},
        )
    if (
        node.attributes.get("external", False) is not False
        or node.attributes.get("plane") not in ALLOWED_TARGET_PLANES
    ):
        raise AdapterRejectedError(
            "target would route outside the range; stimulus egress is range-only",
            code=EGRESS_DENIED,
            details={"target": name},
        )
    return node


def resolve_targets(
    mock: ProviderInventory, reservation_id: str, names: Iterable[str], tenant: str
) -> list[ProviderResource]:
    return [resolve_target(mock, reservation_id, name, tenant) for name in names]


def require_targets(targets: list[ProviderResource], what: str = "stimulus") -> None:
    """A stimulus must act on at least one range-owned target (fail closed)."""
    if not targets:
        raise AdapterRejectedError(
            f"a {what} run needs at least one range-owned target",
            code=TARGET_NOT_FOUND,
        )


def enforce_os_prerequisite(node: ProviderResource, required_os: Iterable[str] | None) -> None:
    """Reject when a technique's OS prerequisite is not met by the target node."""
    allowed = {o.lower() for o in (required_os or ())}
    if not allowed:
        return
    node_os = node.attributes.get("os")
    if not isinstance(node_os, str) or node_os.lower() not in allowed:
        raise AdapterRejectedError(
            "target does not meet the technique's OS prerequisite",
            code=OS_PREREQUISITE_UNMET,
            details={"target": node.name, "required_os": sorted(allowed)},
        )


def string_list(value: Any, name: str) -> list[str]:
    """A list/tuple of non-empty strings, or a rejection (fail closed)."""
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise AdapterRejectedError(
            f"{name} must be a list of names",
            code="invalid_parameters",
            details={"parameter": name},
        )
    items = list(value)
    if not items or not all(isinstance(i, str) and i for i in items):
        raise AdapterRejectedError(
            f"{name} must be a non-empty list of names",
            code="invalid_parameters",
            details={"parameter": name},
        )
    return items


def require_snapshot(snapshot_receipt_id: Any) -> str:
    """A snapshot receipt id must be present (and look like one) when a technique needs it."""
    if not isinstance(snapshot_receipt_id, str) or not snapshot_receipt_id.startswith("rct_"):
        raise AdapterRejectedError(
            "this technique requires a snapshot-before receipt and none was supplied",
            code=SNAPSHOT_REQUIRED,
            details={"parameter": "snapshot_receipt_id"},
        )
    return snapshot_receipt_id


def screened_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AdapterRejectedError(
            f"{name} must be a map", code="invalid_parameters", details={"parameter": name}
        )
    return value
