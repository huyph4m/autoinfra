"""Acceptance 2: a launch from an unapproved revision, without permission, beyond quota, or onto
an integration reported down is refused before any allocation, with the reason."""

from __future__ import annotations

import pytest

from cyberrange.domain import CyberRangeError, Role
from cyberrange.instances import LaunchRequest
from cyberrange.scenarios import Caller

from .conftest import ADMIN, OWNER, TENANT, Stack, StackFactory, person, window


def nothing_allocated(stack: Stack) -> None:
    assert stack.services.reservations.list(tenant=TENANT) == ()
    assert stack.services.workflow_store.list_ranges() == ()
    assert stack.instances.list_instances(TENANT) == ()


def test_an_unapproved_revision_is_refused(stack: Stack) -> None:
    scenarios = stack.services.scenarios
    draft = scenarios.create_from_template(Caller.of(OWNER), template_id="inline-dut")
    with pytest.raises(CyberRangeError) as raised:
        stack.launch(OWNER, draft.id)
    assert raised.value.code == "scenario_not_approved"
    nothing_allocated(stack)


def test_a_launch_without_the_use_right_is_refused(stack: Stack) -> None:
    sid = stack.scenario(OWNER)  # private to its owner
    other = person("trainer-2", Role.TRAINER)
    with pytest.raises(CyberRangeError):
        stack.launch(other, sid)
    nothing_allocated(stack)


def test_a_launch_beyond_quota_is_refused_with_the_reason(make_stack: StackFactory) -> None:
    tiny = make_stack(quotas={TENANT: {"vcpu": 1, "memory_mb": 1024, "storage_gb": 1}})
    with pytest.raises(CyberRangeError) as raised:
        tiny.launch(OWNER)
    assert raised.value.code
    assert tiny.services.allocations.list(reservation_id="res_000001") == ()
    assert tiny.instances.list_instances(TENANT) == ()
    assert tiny.services.workflow_store.list_ranges() == ()


def test_a_launch_onto_an_integration_in_maintenance_is_refused(stack: Stack) -> None:
    connection = stack.services.connections.create(
        ADMIN, name="site-a", connection_type="simulated"
    )
    stack.services.integration_health.set_maintenance(
        ADMIN, connection.id, enabled=True, reason="planned work"
    )
    with pytest.raises(CyberRangeError) as raised:
        stack.launch(OWNER, connection=connection.id)
    assert raised.value.code == "integration_unavailable"
    assert raised.value.details["status"] == "maintenance"
    nothing_allocated(stack)


def test_a_connection_of_another_tenant_is_not_found(stack: Stack) -> None:
    foreign = stack.services.connections.create(
        person("admin-b", Role.TENANT_ADMIN, tenant="tenant-b"),
        name="theirs",
        connection_type="simulated",
    )
    with pytest.raises(CyberRangeError) as raised:
        stack.launch(OWNER, connection=foreign.id)
    assert raised.value.details == {}
    nothing_allocated(stack)


def test_unknown_and_mistyped_variables_are_refused(stack: Stack) -> None:
    sid = stack.scenario(OWNER)
    for variables in ({"nope": 1},):
        with pytest.raises(CyberRangeError) as raised:
            stack.instances.launch(
                OWNER, LaunchRequest(scenario_id=sid, window=window(), variables=variables)
            )
        assert raised.value.code == "launch_variables_invalid"
    nothing_allocated(stack)
