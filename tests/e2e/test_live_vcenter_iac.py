"""OPT-IN live run of the vCenter-under-IaC path against the owner's vCenter (task T57).

Skipped unless ``live_iac_gate`` approves (see ``docs/runbooks/vcenter.md``). It runs the same
function as the default-gate test, ``run_iac_path``, so the assertions are identical; only the
fixture differs: the real ``PyVmomiClient`` for the one opted-in site and the live OpenTofu
engine behind the connection gate. It touches only the folder, resource pool and network range
the owner configured; objects in that area without a reservation tag are reported, never removed.
It has not been run by the project.
"""

from __future__ import annotations

import os

import pytest

from cyberrange.adapters import ConnectionRef
from cyberrange.api import Settings, build_services
from cyberrange.domain import RandomIdFactory, SystemClock
from cyberrange.providers.esxi.compose import live_vcenter_iac

from .harness import BIG_QUOTA, TENANT
from .vcenter_iac import (
    CONNECTION_VAR,
    CONNECTION_VERSION_VAR,
    HOLDING_VAR,
    TEMPLATE_VAR,
    live_iac_gate,
    run_iac_path,
)

_GATE = live_iac_gate(os.environ)

pytestmark = pytest.mark.skipif(not _GATE.ok, reason=_GATE.reason)


def test_vcenter_iac_path_on_the_owners_vcenter() -> None:
    settings = Settings.from_env(
        {**os.environ, "CYBERRANGE_JOB_EXECUTOR": "inline", "CYBERRANGE_STORAGE": "sqlite"}
    ).model_copy(update={"tenant_quotas": {TENANT: BIG_QUOTA}})
    assert set(settings.esxi_sites) == {_GATE.site}
    connection = ConnectionRef(
        connection_id=os.environ[CONNECTION_VAR],
        connection_type="vcenter",
        secret_version=int(os.environ.get(CONNECTION_VERSION_VAR, "1")),
    )
    wiring = live_vcenter_iac(
        os.environ, connection=connection, holding_network=os.environ[HOLDING_VAR]
    )
    services = build_services(
        settings, clock=SystemClock(), ids=RandomIdFactory(), vcenter_iac=wiring
    )
    try:
        report = run_iac_path(
            services,
            site=str(_GATE.site),
            implementation="opentofu",
            template=os.environ[TEMPLATE_VAR],
        )
        assert report.leftovers == ()
    finally:
        services.close()
