"""T27: teardown operations on a resource that was never created are ``already_absent``
(telemetry.collection.stop, telemetry.artifacts.export, physical.pdu.power_off), and the
ownership guard is unchanged."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.adapters.testing import Env


def test_collection_stop_on_an_absent_collector_is_already_absent(env: Env) -> None:
    receipt = env.site.telemetry.call(env.ctx_a, "telemetry.collection.stop", "s", target="col")
    assert receipt.ok and receipt.outputs["already_absent"] is True
    assert env.provider.inventory(env.ctx_a.reservation_id) == ()


def test_collection_stop_still_stops_an_existing_collector(env: Env) -> None:
    t = env.site.telemetry
    t.call(env.ctx_a, "telemetry.collector.attach", "a", target="col").raise_for_status()
    t.call(env.ctx_a, "telemetry.collection.start", "st", target="col").raise_for_status()
    receipt = t.call(env.ctx_a, "telemetry.collection.stop", "sp", target="col")
    assert receipt.ok and "already_absent" not in receipt.outputs
    col = env.provider.by_name(env.ctx_a.reservation_id, "col", ("collector",))
    assert col is not None and col.running is False


def test_collection_stop_refuses_another_reservations_collector(env: Env) -> None:
    t = env.site.telemetry
    t.call(env.ctx_b, "telemetry.collector.attach", "a", target="col").raise_for_status()
    foreign = env.provider.by_name(env.ctx_b.reservation_id, "col", ("collector",))
    assert foreign is not None
    receipt = t.call(env.ctx_a, "telemetry.collection.stop", "s", resource_id=foreign.id)
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == ErrorCode.OUTSIDE_CONTEXT


def test_export_from_an_absent_collector_succeeds_with_no_artifacts(env: Env) -> None:
    receipt = env.site.telemetry.call(env.ctx_a, "telemetry.artifacts.export", "x", target="col")
    assert receipt.ok
    assert receipt.outputs["already_absent"] is True
    assert receipt.artifacts == ()


def test_export_from_an_existing_collector_is_unchanged(env: Env) -> None:
    t = env.site.telemetry
    t.call(env.ctx_a, "telemetry.collector.attach", "a", target="col").raise_for_status()
    t.call(
        env.ctx_a, "telemetry.source.configure", "s", target="pcap", collector="col", kind="pcap"
    ).raise_for_status()
    receipt = t.call(env.ctx_a, "telemetry.artifacts.export", "x", target="col")
    assert receipt.ok and "already_absent" not in receipt.outputs
    assert len(receipt.artifacts) == 1


def test_pdu_power_off_on_an_absent_lease_is_already_absent(env: Env) -> None:
    """The gap was real: ``_pdu`` resolved the lease and raised resource_not_found."""
    receipt = env.site.physical.call(env.ctx_a, "physical.pdu.power_off", "o", target="dut-1")
    assert receipt.ok and receipt.outputs["already_absent"] is True


def test_pdu_power_off_still_powers_off_a_held_lease_and_refuses_a_foreign_one(env: Env) -> None:
    p = env.site.physical
    p.call(env.ctx_b, "physical.device.reserve", "r", target="dut-1").raise_for_status()
    foreign = env.provider.by_name(env.ctx_b.reservation_id, "dut-1", ("device_lease",))
    assert foreign is not None
    refused = p.call(env.ctx_a, "physical.pdu.power_off", "o", resource_id=foreign.id)
    assert refused.status is ReceiptStatus.REJECTED
    assert refused.error_code == ErrorCode.OUTSIDE_CONTEXT
    p.call(env.ctx_a, "physical.device.reserve", "r2", target="dut-2").raise_for_status()
    own = p.call(env.ctx_a, "physical.pdu.power_off", "o2", target="dut-2")
    assert own.ok and "already_absent" not in own.outputs
