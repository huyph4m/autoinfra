"""Stimulus adapters (plan §5, §6.3, §10.3): TRex, Ostinato, Atomic Red Team, Caldera.

Each tool is a traffic/attack-family adapter (the T06 contract) split into *adapter logic*
-- the shared :class:`StimulusAdapter` and safety layer -- and a :class:`StimulusDriver`.
The platform ships a **simulated driver only**: no network client, socket, subprocess or
real tool library. Emulation content is identifiers and metadata (ATT&CK technique IDs,
profile and planner names, declarative stream field specs, counters) -- never payloads,
packet bytes, exploit code or commands (CLAUDE.md safety boundary; plan §2, §9).

What callers (the resolver T12, the run controller T14) use:

* ``build_stimulus_adapters(provider, clock=, ids=, audit=, approve=)`` -> a
  :class:`StimulusSite` with ``trex``, ``ostinato``, ``atomic`` and ``caldera`` adapters on
  one shared :class:`~cyberrange.adapters.mock.MockProvider`. The resolver selects an
  adapter by its sealed :class:`CapabilityManifest` (``*_manifest()``); the run controller
  drives it through the ``stimulus.*`` operations and ``lifecycle.stop`` (the emergency
  stop that retains results).
* ``plant_range_node(...)`` -> record a topology node a run may target (range-owned). The
  stimulus adapters read these to prove target ownership; they never create or remove them.

Lifecycle (one engine resource per attach):
``stimulus.engine.attach`` -> ``stimulus.profile.configure`` (binds an approved profile and
budgets; enforces rate/duration/volume, target ownership, egress, OS prerequisites and the
Atomic snapshot-before rule) -> ``stimulus.run.start`` -> ``stimulus.run.pause`` /
``resume`` / ``stop`` -> ``stimulus.results.export`` -> ``stimulus.engine.detach``. A run
stops itself when its duration budget is reached; ``lifecycle.stop`` halts every running
stimulus of the reservation and returns a :class:`StopReceipt` while keeping the ground
truth so far.

Contract for the run controller (T14):

* **Settling.** A run stops itself at its duration deadline, but the stop is recorded when
  the next call of the reservation arrives (``results.export``, ``run.*``,
  ``profile.configure`` and ``lifecycle.stop`` all settle first). The controller should
  issue a settling call (``results.export`` or ``lifecycle.stop``) at phase end.
* **Export before cleanup.** Ground truth lives on the engine row, so ``lifecycle.cleanup``
  and ``engine.detach`` remove it. The controller must export ground truth
  (``results.export`` or ``export_artifacts``) *before* cleanup so no teardown path erases
  evidence (invariant 5).
* **Snapshot receipt.** The Atomic snapshot-before rule is only *format*-checked here (an
  ``rct_`` receipt id must be supplied for a technique that requires one). The run
  controller must verify that the receipt exists for the reservation, is a successful
  snapshot operation and is not stale; this package does not.
* **Targets.** Nodes are planted with ``plant_range_node(..., tenant=...)``; only
  ``lab_data`` nodes of the caller's tenant are valid targets. Every call needs the
  ``engine_control`` secret reference in its ``WorkloadContext``.
* **Mid-run changes.** ``profile.configure`` on a running or paused engine is rejected
  (``engine_busy``); the recorded profile and budgets are the ones the run started with.
"""

from cyberrange.stimulus.atomic import (
    APPROVED_TECHNIQUES,
    AtomicRedTeamAdapter,
    AtomicRedTeamDriver,
    atomic_driver,
    atomic_manifest,
)
from cyberrange.stimulus.base import StimulusAdapter, engine_status
from cyberrange.stimulus.caldera import (
    APPROVED_ADVERSARIES,
    APPROVED_PLANNERS,
    CalderaAdapter,
    CalderaDriver,
    caldera_driver,
    caldera_manifest,
)
from cyberrange.stimulus.driver import ResolvedConfig, SimulatedDriver, StimulusDriver
from cyberrange.stimulus.factory import (
    StimulusSite,
    build_stimulus_adapters,
    plant_range_node,
)
from cyberrange.stimulus.manifests import STIMULUS_VERSION, stimulus_manifest
from cyberrange.stimulus.ostinato import (
    OstinatoAdapter,
    OstinatoDriver,
    ostinato_driver,
    ostinato_manifest,
)
from cyberrange.stimulus.records import (
    GroundTruthEvent,
    GroundTruthRecord,
    StopReason,
    StopReceipt,
)
from cyberrange.stimulus.safety import (
    RANGE_NODE_KIND,
    STIMULUS_ERROR_CODES,
)
from cyberrange.stimulus.trex import TRexAdapter, TRexDriver, trex_driver, trex_manifest

__all__ = [
    "APPROVED_ADVERSARIES",
    "APPROVED_PLANNERS",
    "APPROVED_TECHNIQUES",
    "RANGE_NODE_KIND",
    "STIMULUS_ERROR_CODES",
    "STIMULUS_VERSION",
    "AtomicRedTeamAdapter",
    "AtomicRedTeamDriver",
    "CalderaAdapter",
    "CalderaDriver",
    "GroundTruthEvent",
    "GroundTruthRecord",
    "OstinatoAdapter",
    "OstinatoDriver",
    "ResolvedConfig",
    "SimulatedDriver",
    "StimulusAdapter",
    "StimulusDriver",
    "StimulusSite",
    "StopReason",
    "StopReceipt",
    "TRexAdapter",
    "TRexDriver",
    "atomic_driver",
    "atomic_manifest",
    "build_stimulus_adapters",
    "caldera_driver",
    "caldera_manifest",
    "engine_status",
    "ostinato_driver",
    "ostinato_manifest",
    "plant_range_node",
    "stimulus_manifest",
    "trex_driver",
    "trex_manifest",
]
