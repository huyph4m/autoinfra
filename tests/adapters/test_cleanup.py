"""AC3: after cleanup the provider holds nothing created under that context, and cleanup
never removes resources of another context (or unowned site infrastructure)."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, ProviderResource, ReceiptStatus
from cyberrange.adapters.testing import (
    SITE,
    Env,
    compute_scenario,
    network_scenario,
    physical_scenario,
    telemetry_scenario,
)


def _provision(env: Env, ctx) -> set[str]:  # type: ignore[no-untyped-def]
    created: set[str] = set()
    site = env.site
    for name in ("ids",):
        r = site.compute.call(ctx, "compute.vm.clone", f"pre.{name}", target=name, template="t")
        created |= {x.id for x in r.raise_for_status().resources_created}
    plan = [
        (site.compute, compute_scenario(ctx)),
        (site.network, network_scenario(ctx)),
        (site.physical, physical_scenario(ctx)),
        (site.telemetry, telemetry_scenario(ctx)),
    ]
    for adapter, requests in plan:
        for request in requests:
            created |= {
                x.id for x in adapter.execute(ctx, request).raise_for_status().resources_created
            }
    site.compute.power_on(ctx, "on", "web").raise_for_status()
    return created


def _plant_unowned(env: Env) -> ProviderResource:
    return env.provider.plant(
        ProviderResource(id="rsc_infra1", kind="segment", name="uplink", provider="mock", site=SITE)
    )


def test_cleanup_removes_everything_of_the_context_and_nothing_else(env: Env) -> None:
    infra = _plant_unowned(env)
    created_a = _provision(env, env.ctx_a)
    _provision(env, env.ctx_b)
    b_before = {r.id: r for r in env.provider.inventory(env.ctx_b.reservation_id)}
    devices_before = env.provider.inventory(kinds=("device",))

    released: set[str] = set()
    # Teardown order: workloads first (removes their bindings), then networks, etc.
    for adapter in (env.site.telemetry, env.site.physical, env.site.compute, env.site.network):
        receipt = adapter.cleanup(env.ctx_a, f"cleanup.{adapter.name}")
        assert receipt.ok, receipt.error
        released |= {r.id for r in receipt.resources_released}

    assert env.provider.inventory(env.ctx_a.reservation_id) == ()
    assert created_a <= released, "every created resource has a cleanup receipt"
    assert {r.id: r for r in env.provider.inventory(env.ctx_b.reservation_id)} == b_before
    assert env.provider.find(infra.id) == infra
    assert env.provider.inventory(kinds=("device",)) == devices_before


def test_cleanup_of_a_subset_and_of_foreign_ids(env: Env) -> None:
    _provision(env, env.ctx_a)
    _provision(env, env.ctx_b)
    infra = _plant_unowned(env)
    b_vm = env.provider.by_name(env.ctx_b.reservation_id, "db", ("vm",))
    assert b_vm is not None
    before = env.provider.snapshot()

    foreign = env.site.compute.cleanup(env.ctx_a, "c1", resource_ids=[b_vm.id])
    assert foreign.status is ReceiptStatus.REJECTED
    assert foreign.error_code == ErrorCode.OUTSIDE_CONTEXT
    unowned = env.site.network.cleanup(env.ctx_a, "c2", resource_ids=[infra.id])
    assert unowned.error_code == ErrorCode.OUTSIDE_CONTEXT
    missing = env.site.compute.cleanup(env.ctx_a, "c3", resource_ids=["rsc_nope"])
    assert missing.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert env.provider.snapshot() == before

    a_db = env.provider.by_name(env.ctx_a.reservation_id, "db", ("vm",))
    assert a_db is not None
    subset = env.site.compute.cleanup(env.ctx_a, "c4", resource_ids=[a_db.id])
    assert subset.ok
    assert [r.id for r in subset.resources_released] == [a_db.id]
    assert env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",)) is not None


def test_delete_refuses_when_a_dependent_belongs_to_another_reservation(env: Env) -> None:
    env.site.compute.call(env.ctx_a, "compute.vm.clone", "a", target="web", template="t")
    vm = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    assert vm is not None
    # A corrupt provider state: another reservation's container on our VM.
    env.provider.plant(
        ProviderResource(
            id="rsc_foreign1",
            kind="container",
            name="intruder",
            provider="mock",
            site=SITE,
            reservation_id=env.ctx_b.reservation_id,
            parent_id=vm.id,
        )
    )
    before = env.provider.snapshot()
    receipt = env.site.compute.delete(env.ctx_a, "del", "web")
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == ErrorCode.RESOURCE_IN_USE
    assert env.provider.snapshot() == before


def test_cleanup_after_stop_keeps_nothing_and_second_cleanup_is_noop(env: Env) -> None:
    _provision(env, env.ctx_a)
    env.site.compute.stop(env.ctx_a, "stop").raise_for_status()
    assert not any(r.running for r in env.provider.inventory(env.ctx_a.reservation_id))
    env.site.compute.cleanup(env.ctx_a, "c").raise_for_status()
    again = env.site.compute.cleanup(env.ctx_a, "c-again")
    assert again.ok and again.resources_released == ()
    assert env.site.compute.provider_inventory(env.ctx_a.reservation_id) == ()


def test_segment_delete_refused_while_attached(env: Env) -> None:
    env.site.compute.call(env.ctx_a, "compute.vm.clone", "a", target="web", template="t")
    env.site.network.call(env.ctx_a, "network.segment.create", "s", target="lan")
    env.site.network.call(
        env.ctx_a,
        "network.port.bind",
        "b",
        target="web:eth0",
        workload="web",
        port="eth0",
        segment="lan",
    ).raise_for_status()
    refused = env.site.network.call(env.ctx_a, "network.segment.delete", "d", target="lan")
    assert refused.error_code == ErrorCode.RESOURCE_IN_USE
    # Deleting the workload removes its binding (listed in the receipt) ...
    deleted = env.site.compute.delete(env.ctx_a, "dw", "web")
    assert {r.kind for r in deleted.resources_released} == {"vm", "port_binding"}
    # ... and then the segment can go.
    assert env.site.network.call(env.ctx_a, "network.segment.delete", "d2", target="lan").ok
