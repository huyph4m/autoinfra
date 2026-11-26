"""Test cases and binding rules aligned to the real T11 stimulus manifests (plan §6.1, §6.3).

T12 shipped a catalog written against stand-in manifests (``testcases/fixtures.py``): its
binding rules name ``trex-traffic``, its capability tags are ``stateful`` / ``replay`` and
its profile names are free-form. The real T11 adapters are named ``trex``, ``ostinato``,
``atomic-red-team`` and ``caldera``, declare dotted capability tags (``traffic.stateful``,
``packet.craft``, ``attack.technique`` ...) and accept only allowlisted profiles, techniques
and adversaries, so resolving the T12 catalog against them yields ``NEEDS_AUTHORING``
(no silent fallback). The run controller therefore ships this catalog, built from the real
manifests' vocabulary: every profile, technique, adversary and planner named here is on the
corresponding T11 allowlist. It includes multi-requirement bundles (plan §6.2 step 3).

Content is identifiers and metadata only: ATT&CK technique IDs and profile names, never
payloads or commands.
"""

from __future__ import annotations

from cyberrange.domain import Clock, IdFactory
from cyberrange.testcases import TestCaseCatalog, load_catalog

RUN_TEST_CASES_YAML = """
test_cases:
  - id: tcs_runIpsBaseline
    title: IPS baseline HTTP mix
    objective: Business-like HTTP traffic crosses the inline IPS and is visible to telemetry.
    scenario_family: ips_ngfw
    control_class: ips
    safety_class: standard_training
    requirements:
      - id: req_baseline_http
        input_kind: traffic_profile
        source_role: generator
        destination_role: traffic_sink
        protocol: tcp
        ports: [80, 443]
        require_inspection: true
        capabilities: [traffic.stateful]
        profile: astf-http
        rate_pps: 20000
        duration_seconds: 120
        expected_telemetry: [flow, ips_alert]
    variants:
      - id: default
        title: Default rate
      - id: short
        title: Short run
        duration_seconds: 60
    tags: [baseline, ips]

  - id: tcs_runIpsMalformedHeader
    title: IPS malformed-header protocol variation
    objective: A crafted header variation on the inspected path is detected by the IPS.
    scenario_family: ips_ngfw
    control_class: ips
    safety_class: standard_training
    requirements:
      - id: req_header_variation
        input_kind: crafted_stream
        source_role: generator
        destination_role: traffic_sink
        protocol: tcp
        ports: [80]
        require_inspection: true
        capabilities: [packet.craft, protocol.variation]
        profile: tcp-syn-variation
        rate_pps: 2000
        duration_seconds: 90
        expected_telemetry: [ips_alert]
    variants:
      - id: default
        title: Default
    tags: [ips, protocol_variation]

  - id: tcs_runEdrDiscovery
    title: EDR system-information discovery
    objective: The EDR records ATT&CK discovery techniques on a range-owned endpoint.
    scenario_family: edr
    control_class: edr
    safety_class: controlled_validation
    requirements:
      - id: req_discovery
        input_kind: attack_technique
        destination_role: endpoint
        capabilities: [attack.technique]
        technique_ids: [T1016, T1082]
        target_os: [linux, windows]
        profile: endpoint-baseline
        duration_seconds: 120
        expected_telemetry: [edr_alert, endpoint]
    variants:
      - id: default
        title: Default
    tags: [discovery, edr]

  - id: tcs_runEdrPersistence
    title: EDR autostart persistence visibility
    objective: The EDR records an autostart persistence technique (snapshot required).
    scenario_family: edr
    control_class: edr
    safety_class: controlled_validation
    requirements:
      - id: req_persistence
        input_kind: attack_technique
        destination_role: endpoint
        capabilities: [attack.technique, snapshot.required]
        technique_ids: [T1547.001]
        target_os: [windows]
        snapshot_required: true
        profile: endpoint-persistence
        duration_seconds: 120
        expected_telemetry: [edr_alert]
    variants:
      - id: default
        title: Default
    tags: [edr, persistence]

  - id: tcs_runEdrAdversary
    title: EDR multi-step adversary emulation
    objective: The EDR detects a discovery-baseline adversary profile across steps.
    scenario_family: edr
    control_class: edr
    safety_class: controlled_validation
    requirements:
      - id: req_adversary
        input_kind: adversary_profile
        destination_role: endpoint
        capabilities: [adversary.profile, multi_step]
        adversary_profile: discovery-baseline
        planner: sequential
        target_os: [linux, windows]
        profile: op-baseline
        duration_seconds: 300
        expected_telemetry: [edr_alert, endpoint]
    variants:
      - id: default
        title: Default
    tags: [adversary, edr]

  - id: tcs_runBundleIpsEdr
    title: IPS and EDR bundle (baseline load, crafted variation, endpoint action)
    objective: >-
      A bundled run: TRex baseline load, an Ostinato packet variation and an Atomic Red Team
      endpoint action share one timeline and one correlation ID.
    scenario_family: ips_ngfw
    control_class: ips
    safety_class: controlled_validation
    requirements:
      - id: req_bundle_baseline
        input_kind: traffic_profile
        source_role: generator
        destination_role: traffic_sink
        protocol: tcp
        ports: [80, 443]
        require_inspection: true
        capabilities: [traffic.stateful]
        profile: astf-http
        rate_pps: 10000
        duration_seconds: 120
        expected_telemetry: [flow, ips_alert]
      - id: req_bundle_craft
        input_kind: crafted_stream
        source_role: generator
        destination_role: traffic_sink
        protocol: tcp
        ports: [80]
        require_inspection: true
        capabilities: [packet.craft, protocol.variation]
        profile: tcp-syn-variation
        rate_pps: 1000
        duration_seconds: 90
        expected_telemetry: [ips_alert]
      - id: req_bundle_endpoint
        input_kind: attack_technique
        destination_role: endpoint
        capabilities: [attack.technique]
        technique_ids: [T1016, T1082]
        target_os: [linux, windows]
        profile: endpoint-baseline
        duration_seconds: 60
        expected_telemetry: [edr_alert, endpoint]
    variants:
      - id: default
        title: Default
    tags: [bundle, edr, ips]
"""

RUN_BINDING_RULES_YAML = """
binding_rules:
  - id: br-run-traffic-profile
    description: High-rate repeatable stateful or stateless workload (plan section 6.3 row 1).
    predicate:
      input_kind: traffic_profile
    preferred: trex
    complement: ostinato

  - id: br-run-pcap-replay
    description: PCAP replay through the universal path (plan section 6.3 row 5).
    predicate:
      input_kind: pcap
    preferred: trex
    fallbacks: []

  - id: br-run-crafted-stream
    description: Precise packet craft or protocol variation (plan section 6.3 row 2).
    predicate:
      input_kind: crafted_stream
    preferred: ostinato
    complement: trex

  - id: br-run-attack-technique
    description: Non-destructive endpoint behaviour validation (plan section 6.3 row 3).
    predicate:
      input_kind: attack_technique
    preferred: atomic-red-team
    complement: trex
    max_safety_class: controlled_validation

  - id: br-run-adversary-profile
    description: Coordinated time-sequenced endpoint emulation (plan section 6.3 row 4).
    predicate:
      input_kind: adversary_profile
    preferred: caldera
    complement: trex
    max_safety_class: controlled_validation
"""


def load_run_catalog(*, clock: Clock, ids: IdFactory) -> TestCaseCatalog:
    """The run controller's catalog, aligned with the real T11 manifests."""
    return load_catalog(RUN_TEST_CASES_YAML, RUN_BINDING_RULES_YAML, clock=clock, ids=ids)
