"""Ostinato packet crafter: simulated driver and adapter (plan §5, §6.3).

Ostinato performs protocol-aware packet crafting and controlled replay. This driver is
simulated: it binds no real interface and emits no packets. It accepts *declarative stream
field specs* (protocol, field names and counts -- never packet bytes or payloads), runs
bounded crafted streams, and reports stream counters, a capture reference, the packet
profile version and any errors.
"""

from __future__ import annotations

from cyberrange.adapters import AdapterRejectedError
from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.stimulus.driver import ResolvedConfig, SimulatedDriver
from cyberrange.stimulus.manifests import stimulus_manifest
from cyberrange.stimulus.records import GroundTruthEvent, GroundTruthRecord, StopReason
from cyberrange.stimulus.safety import PROFILE_NOT_APPROVED, require_targets
from cyberrange.stimulus.streams import MIN_FRAME_BYTES, STREAM_PROTOCOLS, StreamSpec

APPROVED_PROFILES = frozenset(
    {
        "arp-sweep",
        "tcp-syn-variation",
        "dns-query-mix",
        "icmp-echo",
        "vlan-tagging",
    }
)
DEFAULT_RATE_PPS = 100


def ostinato_manifest() -> CapabilityManifest:
    return stimulus_manifest(
        name="ostinato",
        provider="ostinato",
        description="Simulated Ostinato protocol-aware packet crafting and controlled replay.",
        capabilities=["packet.craft", "stream.replay", "protocol.variation"],
        tool={
            "tool_type": "packet_crafter",
            "modes": ["craft", "replay"],
            "protocols": list(STREAM_PROTOCOLS),
            "capacity": {"engine": 16},
            "locality": "in_range",
            "attachment_method": "bound_interface",
        },
        inputs={
            "accepts": [InputKind.CRAFTED_STREAM],
            "supports_seed": True,
            "rate_pps": [0, 100_000],
            "duration_seconds": [1, 600],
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
            "max_duration_seconds": 600,
            "max_rate_pps": 100_000,
            "max_volume_bytes": 1_000_000_000,
        },
        required_approvals=["range_operator"],
        result_schema=[
            {"name": "streams", "type": "integer", "unit": "count"},
            {"name": "packets", "type": "integer", "unit": "packets"},
            {"name": "errors", "type": "integer", "unit": "count"},
        ],
        artifact_types=["ground_truth", "capture"],
    )


class OstinatoDriver(SimulatedDriver):
    name = "ostinato"
    input_kinds = (InputKind.CRAFTED_STREAM,)

    def validate_config(self, config: ResolvedConfig, targets: list[ProviderResource]) -> None:
        self.approve_profile(config, APPROVED_PROFILES)
        require_targets(targets, "crafted-stream")
        if not config.streams:
            raise AdapterRejectedError(
                "a crafted-stream run needs at least one declarative stream field spec",
                code=PROFILE_NOT_APPROVED,
                details={"profile": config.profile},
            )
        for spec in config.streams:  # closed schema, re-checked on every parse
            StreamSpec.parse(spec)

    def _stream_packets(self, config: ResolvedConfig, elapsed_seconds: int) -> list[int]:
        """Packets per stream (in the stored order) after ``elapsed_seconds``: an even share
        of the rate, capped by each stream's own ``packet_count``."""
        rate = config.rate_pps if config.rate_pps is not None else DEFAULT_RATE_PPS
        share = (rate * elapsed_seconds) // max(1, len(config.streams))
        return [min(share, int(spec.get("packet_count", share))) for spec in config.streams]

    def implied_volume_bytes(self, config: ResolvedConfig) -> int:
        packets = self._stream_packets(config, config.duration_seconds)
        return sum(
            p * int(spec.get("frame_bytes", MIN_FRAME_BYTES))
            for p, spec in zip(packets, config.streams, strict=True)
        )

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
        rng = self.rng(config, "ostinato")
        packets_each = self._stream_packets(config, elapsed_seconds)
        remaining = self.volume_budget(config)  # counters never exceed the volume budget
        order = sorted(range(len(config.streams)), key=lambda i: str(config.streams[i]["protocol"]))
        events: list[GroundTruthEvent] = []
        total_packets = 0
        total_bytes = 0
        errors = 0
        for index, stream_index in enumerate(order):
            spec = config.streams[stream_index]
            protocol = str(spec["protocol"])
            frame_bytes = int(spec.get("frame_bytes", MIN_FRAME_BYTES))
            packets = packets_each[stream_index]
            if remaining is not None:
                packets = min(packets, remaining // frame_bytes)
            stream_bytes = packets * frame_bytes
            if remaining is not None:
                remaining -= stream_bytes
            stream_errors = rng.randint(0, 2)
            errors += stream_errors
            total_packets += packets
            total_bytes += stream_bytes
            events.append(
                GroundTruthEvent(
                    phase="stimulus",
                    name=f"stream-{index}:{protocol}",
                    status="crafted" if stream_errors == 0 else "crafted_with_errors",
                    count=packets,
                    metrics={"bytes": stream_bytes, "errors": stream_errors},
                )
            )
        counters = {
            "streams": len(config.streams),
            "packets": total_packets,
            "bytes": total_bytes,
            "errors": errors,
        }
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
            events=tuple(events),
            telemetry_references=(f"capture:{engine}",),
        )


def ostinato_driver() -> OstinatoDriver:
    return OstinatoDriver(ostinato_manifest())


from cyberrange.stimulus.base import StimulusAdapter  # noqa: E402


class OstinatoAdapter(StimulusAdapter):
    """Ostinato traffic/attack adapter (simulated driver)."""
