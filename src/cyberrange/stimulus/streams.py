"""The closed schema of a declarative Ostinato stream (plan §5, §6.3; CLAUDE.md boundary).

A stream is a *declaration*: a protocol name from an allowlist plus a small closed set of
declarative field names whose values are bounded integers or members of a closed value set.
There is no free-text field and no byte field, so a stream cannot carry a payload, hex or
base64 content, shell text or any other executable content. Anything outside the schema
(unknown key, unknown protocol, wrong type, out-of-range value, nested structure) is
rejected with the stable code :data:`INVALID_STREAM_SPEC`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, StrictInt

from cyberrange.adapters import AdapterRejectedError
from cyberrange.domain import DomainModel, DomainValidationError
from cyberrange.stimulus.safety import INVALID_STREAM_SPEC

MAX_STREAMS = 32
MIN_FRAME_BYTES = 64
MAX_FRAME_BYTES = 1518
MAX_PACKET_COUNT = 1_000_000

STREAM_PROTOCOLS: tuple[str, ...] = (
    "ethernet",
    "ipv4",
    "ipv6",
    "tcp",
    "udp",
    "icmp",
    "arp",
    "vlan",
    "http-header-variation",
)

Protocol = Literal[
    "ethernet",
    "ipv4",
    "ipv6",
    "tcp",
    "udp",
    "icmp",
    "arp",
    "vlan",
    "http-header-variation",
]


def _bounded(low: int, high: int) -> Any:
    return Annotated[StrictInt, Field(ge=low, le=high)]


class StreamSpec(DomainModel):
    """One declarative stream. Every field is optional except ``protocol``."""

    protocol: Protocol
    frame_bytes: _bounded(MIN_FRAME_BYTES, MAX_FRAME_BYTES) = MIN_FRAME_BYTES  # type: ignore[valid-type]
    packet_count: _bounded(1, MAX_PACKET_COUNT) | None = None  # type: ignore[valid-type]
    vlan_id: _bounded(0, 4095) | None = None  # type: ignore[valid-type]
    ttl: _bounded(1, 255) | None = None  # type: ignore[valid-type]
    dscp: _bounded(0, 63) | None = None  # type: ignore[valid-type]
    source_port: _bounded(0, 65535) | None = None  # type: ignore[valid-type]
    destination_port: _bounded(0, 65535) | None = None  # type: ignore[valid-type]
    variation_count: _bounded(1, 1024) | None = None  # type: ignore[valid-type]
    tcp_flags: Literal["syn", "syn-ack", "ack", "fin", "rst"] | None = None
    icmp_type: Literal["echo-request", "echo-reply"] | None = None
    arp_operation: Literal["request", "reply"] | None = None
    field_variation: Literal["fixed", "increment", "random"] | None = None
    header_variation: Literal["user-agent-rotation", "accept-rotation", "host-rotation"] | None = (
        None
    )


def parse_streams(value: Any) -> list[dict[str, Any]]:
    """Validate raw ``streams`` input against the closed schema and return the canonical
    stream maps; rejects (never repairs) anything else with :data:`INVALID_STREAM_SPEC`."""
    if isinstance(value, str | bytes) or not isinstance(value, list | tuple):
        raise AdapterRejectedError(
            "streams must be a list of declarative stream specs", code=INVALID_STREAM_SPEC
        )
    if not value or len(value) > MAX_STREAMS:
        raise AdapterRejectedError(
            f"a run needs between 1 and {MAX_STREAMS} declarative streams",
            code=INVALID_STREAM_SPEC,
            details={"max": MAX_STREAMS},
        )
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise AdapterRejectedError(
                "each stream must be a declarative spec map",
                code=INVALID_STREAM_SPEC,
                details={"index": index},
            )
        try:
            spec = StreamSpec.parse(raw)
        except DomainValidationError as exc:
            raise AdapterRejectedError(
                "stream spec is outside the closed declarative schema",
                code=INVALID_STREAM_SPEC,
                details={"index": index, "reason": exc.code},
            ) from exc
        out.append({k: v for k, v in spec.to_data().items() if v is not None})
    return out
