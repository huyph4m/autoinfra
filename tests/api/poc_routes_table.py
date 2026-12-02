"""Every ``/poc`` route with a valid request, for the authorization and tenancy sweeps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .poc_world import (
    LICENCE,
    SECRET_REF,
    PocApiWorld,
    healthy_readings,
)


@dataclass(frozen=True)
class PocRoute:
    method: str
    path: str
    body: Callable[[PocApiWorld], Any] | None = None
    resource: bool = True
    """True when the path names a tenant-owned resource (404 across tenants)."""
    filtered_list: bool = False

    def target(self, w: PocApiWorld) -> str:
        ids = {
            "{charter}": w.charter_id,
            "{reservation}": w.reservation_id,
            "{run}": w.ids["run"],
            "{grant}": w.ids["grant"],
            "{bakeoff}": w.ids["bakeoff"],
        }
        path = self.path
        for key, value in ids.items():
            path = path.replace(key, value)
        return path


def _charter_body(w: PocApiWorld) -> dict[str, Any]:
    from .poc_world import charter_content

    return {"charter": charter_content()}


POC_ROUTES: tuple[PocRoute, ...] = (
    PocRoute("POST", "/poc/charters", _charter_body, resource=False),
    PocRoute("GET", "/poc/charters", resource=False, filtered_list=True),
    PocRoute("GET", "/poc/charters/{charter}"),
    PocRoute("POST", "/poc/charters/{charter}/submit"),
    PocRoute("POST", "/poc/charters/{charter}/approve", lambda w: {"role": "security_approver"}),
    PocRoute("POST", "/poc/charters/{charter}/reject", lambda w: {"role": "security_approver"}),
    PocRoute("POST", "/poc/charters/{charter}/revoke", lambda w: {"reason": "test"}),
    PocRoute(
        "POST", "/poc/reservations/{reservation}/provision", lambda w: {"charter_id": w.charter_id}
    ),
    PocRoute("GET", "/poc/reservations/{reservation}/session"),
    PocRoute("GET", "/poc/reservations/{reservation}/gate"),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/baseline",
        lambda w: {"readings": healthy_readings()},
    ),
    PocRoute("POST", "/poc/reservations/{reservation}/baseline/revoke", lambda w: {"reason": "x"}),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/observations",
        lambda w: {"business_baseline": {"flows_validated": ["web"], "healthy": True}},
    ),
    PocRoute("POST", "/poc/reservations/{reservation}/enforcement/request"),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/enforcement/approve",
        lambda w: {"role": "range_operator", "subject_hash": "sha256:" + "0" * 64},
    ),
    PocRoute("POST", "/poc/reservations/{reservation}/enforcement/enable"),
    PocRoute("POST", "/poc/reservations/{reservation}/enforcement/disable", lambda w: {}),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/runs",
        lambda w: {"stimulus_plan_id": w.plan_id},
    ),
    PocRoute("POST", "/poc/runs/{run}/start"),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/vendor-access",
        lambda w: {"targets": ["dut"], "duration_seconds": 60},
    ),
    PocRoute("GET", "/poc/reservations/{reservation}/vendor-access"),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/vendor-members",
        lambda w: {"principal": "vendor-1", "targets": ["dut"]},
    ),
    PocRoute("GET", "/poc/reservations/{reservation}/vendor-members"),
    PocRoute("POST", "/poc/vendor-grants/{grant}/approve", lambda w: {"role": "security_approver"}),
    PocRoute("POST", "/poc/vendor-grants/{grant}/activate"),
    PocRoute("POST", "/poc/vendor-grants/{grant}/check", lambda w: {"target": "dut"}),
    PocRoute("POST", "/poc/vendor-grants/{grant}/revoke", lambda w: {"reason": "x"}),
    PocRoute("GET", "/poc/reservations/{reservation}/closeout"),
    PocRoute("POST", "/poc/reservations/{reservation}/closeout/revoke-vendor-access"),
    PocRoute("POST", "/poc/reservations/{reservation}/closeout/evidence-retained"),
    PocRoute("POST", "/poc/reservations/{reservation}/closeout/restore", lambda w: {}),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/closeout/secrets-removed",
        lambda w: {"removed": [SECRET_REF]},
    ),
    PocRoute(
        "POST",
        "/poc/reservations/{reservation}/closeout/licences-removed",
        lambda w: {"removed": [LICENCE]},
    ),
    PocRoute("POST", "/poc/reservations/{reservation}/closeout/release"),
    PocRoute("POST", "/poc/bakeoffs", lambda w: w.ids["bakeoff_body"], resource=False),
    PocRoute("GET", "/poc/bakeoffs/{bakeoff}"),
    PocRoute("POST", "/poc/bakeoffs/{bakeoff}/compare"),
)
