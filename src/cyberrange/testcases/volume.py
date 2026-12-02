"""Implied-volume estimate for a requirement bound to a stimulus tool (plan §6.2 step 2).

The stimulus adapters refuse, at configure time, a run whose implied volume (rate x
duration x frame size, or the tool's equivalent) exceeds the requested budget or the
manifest ceiling. The resolver applies the same arithmetic up front so an over-volume
binding never reaches a plan: the candidate is rejected (``volume_exceeded``) and the
resolver falls through to the next candidate, or reports ``NEEDS_AUTHORING``.

The parameters, keyed by manifest ``tool_type`` (so a renamed or second engine of the same
type is modelled alike), mirror the simulated drivers in :mod:`cyberrange.stimulus`
(``tests/testcases/test_volume.py`` pins them to the drivers' own ``implied_volume_bytes``).
A tool type with no entry has no known volume model; the resolver treats that as unverifiable
and rejects the candidate (fail closed) rather than assume zero.
"""

from __future__ import annotations

from dataclasses import dataclass

from cyberrange.adapters import InputKind

_MIN_FRAME_BYTES = 64


@dataclass(frozen=True)
class VolumeModel:
    """How a tool turns rate and duration into bytes."""

    default_rate_pps: int
    frame_bytes: int
    per_stream: bool = False
    """Rate is shared evenly across declared streams (crafted-stream engines)."""
    emits_traffic: bool = True
    """False for endpoint/adversary tools, which generate no measured volume."""


VOLUME_MODELS: dict[str, VolumeModel] = {
    "traffic_generator": VolumeModel(default_rate_pps=1000, frame_bytes=1500),
    "packet_crafter": VolumeModel(
        default_rate_pps=100, frame_bytes=_MIN_FRAME_BYTES, per_stream=True
    ),
    "endpoint_emulation": VolumeModel(default_rate_pps=0, frame_bytes=0, emits_traffic=False),
    "adversary_emulation": VolumeModel(default_rate_pps=0, frame_bytes=0, emits_traffic=False),
}


def implied_volume_bytes(
    tool_type: str,
    *,
    input_kind: InputKind,
    rate_pps: int | None,
    duration_seconds: int,
    stream_count: int,
) -> int | None:
    """The most bytes the run could generate, or ``None`` when the tool has no model."""
    model = VOLUME_MODELS.get(tool_type)
    if model is None:
        return None
    if not model.emits_traffic:
        return 0
    rate = rate_pps if rate_pps is not None else model.default_rate_pps
    if model.per_stream and input_kind is InputKind.CRAFTED_STREAM:
        streams = max(1, stream_count)
        share = (rate * duration_seconds) // streams
        return share * streams * model.frame_bytes
    return rate * duration_seconds * model.frame_bytes
