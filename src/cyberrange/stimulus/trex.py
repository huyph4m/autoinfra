"""TRex traffic generator: simulated driver and adapter (plan §5, §6.3).

TRex drives high-rate stateful (ASTF) or stateless (STL) packet traffic and PCAP replay.
This driver is simulated: it reserves no real ports and sends no packets. It accepts STL /
ASTF / PCAP *profile references* (names and versions, never payloads), maps logical source
and sink roles, and enforces rate and duration budgets; its ground truth is throughput,
loss, latency, flow counters, port health and the profile version.
"""

from __future__ import annotations

from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.stimulus.driver import ResolvedConfig, SimulatedDriver
from cyberrange.stimulus.manifests import stimulus_manifest
from cyberrange.stimulus.records import GroundTruthEvent, GroundTruthRecord, StopReason
from cyberrange.stimulus.safety import require_targets

APPROVED_PROFILES = frozenset(
    {
        "stl-baseline",
        "stl-imix",
        "astf-http",
        "astf-tls",
        "pcap-replay-enterprise",
    }
)
DEFAULT_RATE_PPS = 1000
_FRAME_BYTES = 1500  # a nominal frame size: throughput estimate and volume accounting
_FRAME_BITS = 8 * _FRAME_BYTES


def trex_manifest() -> CapabilityManifest:
    return stimulus_manifest(
        name="trex",
        provider="trex",
        description="Simulated TRex stateful/stateless traffic generator and PCAP replay.",
        capabilities=["traffic.stateless", "traffic.stateful", "pcap.replay", "rate.budget"],
        tool={
            "tool_type": "traffic_generator",
            "modes": ["stl", "astf", "pcap"],
            "protocols": ["ethernet", "ipv4", "ipv6", "tcp", "udp"],
            "capacity": {"engine": 16},
            "locality": "site",
            "attachment_method": "generator_ports",
        },
        inputs={
            "accepts": [InputKind.TRAFFIC_PROFILE, InputKind.PCAP],
            "supports_seed": True,
            "rate_pps": [0, 1_000_000],
            "duration_seconds": [1, 3600],
            "source_roles": ["generator"],
            "destination_roles": [
                "traffic_sink",
                "inline_dut",
                "endpoint",
                "application",
                "database",
            ],
        },
        safety_class="standard_training",
        safety_limits={
            "max_duration_seconds": 3600,
            "max_rate_pps": 1_000_000,
            "max_volume_bytes": 10_000_000_000,
            "max_bandwidth_mbps": 40_000,
        },
        required_approvals=["range_operator"],
        result_schema=[
            {"name": "throughput_pps", "type": "integer", "unit": "pps"},
            {"name": "loss_count", "type": "integer", "unit": "packets"},
            {"name": "latency_avg_us", "type": "integer", "unit": "us"},
        ],
        artifact_types=["ground_truth"],
    )


class TRexDriver(SimulatedDriver):
    name = "trex"
    input_kinds = (InputKind.TRAFFIC_PROFILE, InputKind.PCAP)

    def validate_config(self, config: ResolvedConfig, targets: list[ProviderResource]) -> None:
        self.approve_profile(config, APPROVED_PROFILES)
        require_targets(targets, "traffic")

    def implied_volume_bytes(self, config: ResolvedConfig) -> int:
        rate = config.rate_pps if config.rate_pps is not None else DEFAULT_RATE_PPS
        return rate * config.duration_seconds * _FRAME_BYTES

    def plan(
        self,
        config: ResolvedConfig,
        reservation_id: str,
        engine: str,
        *,
        elapsed_seconds: int,
        planned_seconds: int,
        stop_reason: StopReason,
    ) -> GroundTruthRecord:
        rng = self.rng(config, "trex")
        rate = config.rate_pps if config.rate_pps is not None else DEFAULT_RATE_PPS
        packets_sent = rate * elapsed_seconds
        budget = self.volume_budget(config)
        if budget is not None:  # ground truth never exceeds the volume budget
            packets_sent = min(packets_sent, budget // _FRAME_BYTES)
        loss_ppm = rng.randint(0, 500)
        loss_count = packets_sent * loss_ppm // 1_000_000
        packets_received = packets_sent - loss_count
        base_latency = 40 + rng.randint(0, 60)
        counters = {
            "throughput_pps": rate,
            "throughput_bps": rate * _FRAME_BITS,
            "packets_sent": packets_sent,
            "bytes_sent": packets_sent * _FRAME_BYTES,
            "packets_received": packets_received,
            "loss_count": loss_count,
            "loss_ppm": loss_ppm,
            "latency_min_us": base_latency,
            "latency_avg_us": base_latency + rng.randint(5, 25),
            "latency_max_us": base_latency + rng.randint(40, 120),
            "flows": rng.randint(1, 64),
        }
        events = (
            GroundTruthEvent(
                phase="stimulus",
                name=f"{config.profile}@{config.mode}",
                status="generated",
                count=packets_sent,
                metrics={"rate_pps": rate},
            ),
        )
        return GroundTruthRecord(
            tool=self.name,
            engine=engine,
            reservation_id=reservation_id,
            profile=config.profile,
            profile_version=config.profile_version,
            mode=config.mode,
            seed=config.seed,
            planned_seconds=planned_seconds,
            elapsed_seconds=elapsed_seconds,
            partial=elapsed_seconds < planned_seconds,
            stop_reason=stop_reason,
            counters=counters,
            events=events,
            port_health={"port0": "up", "port1": "up"},
            telemetry_references=(f"flowlog:{engine}",),
        )


def trex_driver() -> TRexDriver:
    return TRexDriver(trex_manifest())


from cyberrange.stimulus.base import StimulusAdapter  # noqa: E402


class TRexAdapter(StimulusAdapter):
    """TRex traffic/attack adapter (simulated driver)."""
