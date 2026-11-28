"""POC helpers for the scenario 4 and 5 tests (task T18): a charter body for an IPS
controlled-validation POC, built only to be posted through the API."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, ControlClass, Role, SafetyClass, SecretRef, TimeWindow
from cyberrange.poc import (
    BaselineCheck,
    BypassTest,
    DataClass,
    DataHandling,
    DutAgreements,
    FailMode,
    PocCharter,
    PocScope,
    ProductBaseline,
    ScorecardDefinition,
    ScoreMeasure,
    StopAuthority,
    TopologyMode,
)
from cyberrange.poc.models import VendorAccessTerms

from .harness import OPERATOR, TRAINER, Who

EVALUATOR_WHO = Who("evaluator-1", (Role.TRAINEE,))  # named as the charter's evaluator only
VENDOR = Who("vendor-1", (Role.VENDOR_OPERATOR,))
BENIGN = "tcs_ipsBaselineHttp"
NEGATIVE = "tcs_ipsMalformedHeader"
SECRET_REF = "secret://tenant-a/poc/vendor-api"
LICENCE = "shield-eval-licence"


def charter_content(**overrides: Any) -> dict[str, Any]:
    """An IPS controlled-validation charter for the ``inline-dut`` template, as a request body
    (no id, tenant or topology: the server owns those)."""
    data: dict[str, Any] = {
        "id": "poc_000001",
        "tenant": "tenant-a",
        "title": "IPS proof of concept",
        "sponsor": "sponsor-1",
        "evaluator": EVALUATOR_WHO.id,
        "control_class": ControlClass.IPS,
        "product": ProductBaseline(
            vendor="acme",
            product="shield",
            version="7.2.1",
            firmware_version="fw-3.1",
            policy_version="pol-1",
        ),
        "topology_mode": TopologyMode.INLINE_TRANSPARENT,
        "scope": PocScope(target_nodes=("target",), dut_nodes=("dut",)),
        "permitted_test_cases": (BENIGN, NEGATIVE),
        "scorecard": ScorecardDefinition(version="sc-1", measures=tuple(ScoreMeasure)),
        "data_handling": DataHandling(
            data_class=DataClass.SYNTHETIC,
            evidence_retention_days=90,
            evidence_access=("evaluator-1",),
            temporary_secret_refs=(SecretRef(ref=SECRET_REF),),
            temporary_licences=(LICENCE,),
        ),
        "window": TimeWindow(
            start=DEFAULT_EPOCH - timedelta(hours=1), end=DEFAULT_EPOCH + timedelta(days=30)
        ),
        "max_run_duration_seconds": 3600,
        "safety_mode": SafetyClass.CONTROLLED_VALIDATION,
        "stop_authority": StopAuthority(primary=TRAINER.id, deputies=(OPERATOR.id,)),
        "agreements": DutAgreements(
            fail_mode=FailMode.FAIL_CLOSED,
            agreed_by=(TRAINER.id, VENDOR.id),
            bypass_test=BypassTest(
                path="hw-bypass", induced_failure="power_loss", expected=FailMode.FAIL_CLOSED
            ),
        ),
        "vendor": VendorAccessTerms(max_access_seconds=3600),
    }
    data.update(overrides)
    body = PocCharter.parse(data).to_data()
    for owned in ("id", "tenant", "topology"):
        body.pop(owned)
    return body


def healthy_readings() -> list[dict[str, Any]]:
    return [{"check": check.value, "passed": True} for check in BaselineCheck]
