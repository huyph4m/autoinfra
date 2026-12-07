# Domain kernel (`cyberrange.domain`)

The shared kernel every package imports (task T01; plan §3, §4.2, §4.3, §8.1, §9, §11).
Models, enums, state machines, errors, hashing, clock and the audit protocol — no
services, no I/O beyond parsing text. **Import everything from `cyberrange.domain`**, never
from its submodules; the submodule layout may change, the package surface may not without
an orchestrator decision. A test (`tests/domain/test_determinism_exports.py`) fails if a
name exported by the package is missing from the tables below, or vice versa.

## Conventions every package relies on

- **Base model.** Every model subclasses `DomainModel`: `frozen=True`, `extra="forbid"`,
  mapping fields are `FrozenDict` and sequence fields are tuples, so nothing nested can be
  mutated either (`ImmutableError`, which is also a `TypeError`). Change a model with
  `model.evolve(**changes)`, which re-validates; `model_copy(update=...)` is routed
  through `evolve` too, so pydantic's copy cannot skip validators. Never use
  `model_construct` on a domain model (it is pydantic's unvalidated escape hatch). Models
  are hashable, so they can go in sets or be dict keys. Parse untrusted input with
  `Model.parse(data)` / `from_yaml` / `from_json`; failures are a
  `DomainValidationError` whose `details["errors"]` lists `{loc, type, msg}` per problem
  (the `type` is a stable code, e.g. `duplicate_node_id`). Input values are never echoed
  into errors, so secrets cannot leak through them.
- **Hashing.** `canonical_hash(obj)` → `"sha256:<64 hex>"` over `canonical_json(obj)`
  (sorted keys, compact, UTF-8; datetimes normalised to UTC; sets sorted; naive datetimes,
  NaN/inf, non-string keys, two entries normalising to the same key, and unknown types are
  rejected rather than guessed). Numbers follow RFC 8785 / ECMAScript `JSON.stringify`:
  an integral float hashes like the equal int (`2.0` ≡ `2`, `-0.0` ≡ `0`, up to 2^53-1)
  and other floats use the ECMAScript shortest form (`1e-7`, `1e+21`), so a topology
  re-serialised by the TypeScript designer keeps its hash. (Keys are sorted by Python code
  point, which differs from RFC 8785's UTF-16 order only for characters outside the
  Basic Multilingual Plane.)
- **Integer range.** A JavaScript number holds integers exactly only up to
  ±(2^53−1) (`MAX_SAFE_INTEGER`); larger ints change value, and so hash, after a
  designer round-trip. Free-form values (`ConfigValue`, `JsonData`, so `config`,
  `variables`, hints, manifest parameters, audit details) therefore reject them, and
  their float branch (`FloatOnly`) never silently turns an int into a rounded float.
  Typed model fields (e.g. `RunManifest.seed`, byte budgets) are not range-limited; keep
  values the designer edits within that range, or carry very large numbers as strings.
  `model.compute_hash()` is the same thing for a model. A model class can declare
  `hash_exclude: ClassVar[frozenset[str]]` for fields that are not content; this is
  honoured wherever the model is nested. Use `derive_key(namespace, *parts)` for
  deterministic idempotency keys.
- **Time and IDs.** Never read the wall clock or generate random IDs in library code.
  Take a `Clock` (`SystemClock` in production, `FixedClock` in tests; `FixedClock.sleep`
  advances time and records the duration for back-off assertions) and an `IdFactory`
  (`RandomIdFactory` in production, `SequentialIdFactory` in tests → `run_000001`). IDs
  are `<prefix>_<alphanumeric>`; use the registered `IdPrefix` members, and add new
  prefixes there (orchestrator change) rather than inventing them locally.
- **Errors.** Raise `CyberRangeError` subclasses; pass a more specific snake_case `code=`
  when useful (`ConflictError("...", code="lock_conflict", details={"holder": ...})`).
  `err.to_dict()` is the API problem body.
- **Secrets and commands.** Models only ever hold `SecretRef` (`secret://...`) pointers.
  In typed fields and `ConfigMap` a reference may be written as `{"ref": "secret://..."}`
  and parses to a `SecretRef`. In `JsonData` maps (audit details, `OpaqueHints`) write it
  as the plain `"secret://..."` string; the guard also accepts the dumped
  `{"ref": "secret://..."}` mapping under a credential-named key.
  Free-form maps (`ConfigMap`, `OpaqueHints`, `AuditDetails`, manifest parameters) run
  `check_no_secrets`, which rejects credential-named keys whose value is not a reference
  (`secret_requires_ref`), command/script-named keys (`provider_command_forbidden`) and
  values that look like key material or embedded credentials, including the scheme-less
  SSO login form `user@domain:password@host` (`secret_value_forbidden`:
  PEM blocks, WireGuard keys, `scheme://user:pass@host`, `password=`-style assignments,
  `enable secret` / `username … password` / `snmp-server community` lines (the URL check
  covers SSO usernames containing `@`, e.g. `administrator@vsphere.local:…@vc`),
  AWS/GitHub/
  Slack/JWT token shapes). Reuse `check_no_secrets` / `find_forbidden_content` for any new
  free-form field.
  - Credential-named keys: `password`, `passwd`, `pwd`, `token`, `secret`, `psk`,
    `passphrase`, `credentials`, `bearer`, `connection_string`, ... anywhere in the key;
    `pass`, `pw`, `community`, `cookie`, `dsn`, `otp` only as the last word or whole key
    (`admin_pass`, `snmp_community` yes; `pass_rate`, `community_name` no); `enable` as
    the whole key; a multi-word key ending in `key`/`keys` (`ssh_key`; but not
    `public_key`, `idempotency_key`, `sort_key`, ...); keys ending in `private`. A bare
    `key`/`keys` is a generic identifier and is not credential-named.
  - Such a key may hold null, a boolean (`credentials_revoked: true`), a secret
    reference, a number if the key also has a count/measure word (`count`, `rate`,
    `ratio`, `threshold`, `timeout`, `ttl`, `days`, `bytes`, `bucket`, `port`, `id`,
    `max`, `version`, ...: `token_count: 3`, `token_bucket_rate: 100`), or a string if the
    key ends in a descriptive word (`policy`, `name`, `mode`, `type`, `kind`, `version`,
    `index`, `enabled`, `format`, `algorithm`: `password_policy: strong`).
    `password: 123456` is rejected.
  - Command-named keys: `command(s)`, `cmd`, `script`, `entrypoint`, `playbook`,
    `user_data`, `cloud_init`, `post_install`, `guest_ops`, ... anywhere in the key;
    `exec`, `shell`, `bash`, `zsh`, `sh`, `powershell`, `pwsh` only as the last word or
    whole key (`startup_shell` yes; `exec_mode`, `bash_version` no); `run` / `do` /
    `steps` / `hook(s)` as whole keys. They may hold only null, a boolean, a number
    (`commands_executed: 2`) or an empty collection (`hooks: []`). In audit details and
    adapter parameters name a normalized adapter command `operation`, never
    `command`/`cmd`.
  - It is a heuristic. It catches the common shapes; it is not a substitute for keeping
    secrets behind references.
- **Loaders.** `load_yaml` (safe loader) and `load_json` reject duplicate keys and
  non-finite numbers, and reject a document over `max_bytes` (default
  `DEFAULT_MAX_DOCUMENT_BYTES` = 1 MiB) before parsing (`document_too_large`). `load_yaml`
  rejects every anchor and alias (`yaml_alias_forbidden`) from the parser event stream,
  before any construction, so expansion attacks cost nothing. All platform YAML/JSON
  from outside goes through these loaders (`tests/domain/test_input_limits.py` enforces it).
- **Value length.** `check_no_secrets` (used for node config, hints, topology variables,
  run parameters, audit details) also rejects any string value longer than
  `MAX_FREEFORM_STRING_LENGTH` (4096 characters) with code `value_too_long`; only the
  path is reported, never the value.

## Topology

`Topology(name, tenant, nodes, links, variables, expected_flows, egress, layout)`.
Nodes carry type, role, plane, ports, image, placement constraints, config schema and
values, health checks, control class, OS, `range_owned`, and an optional
`provider_binding`; links carry type, plane (security zone), two `node:port` endpoints,
bandwidth, subnet, VLAN, routes, `inspection_required` and an optional
`provider_binding` (plan §4.2).

- **Structural validation only** (`Topology.structural_issues()` lists all problems;
  parsing raises with all of them): unique node/link/flow/egress-rule IDs, unique port IDs
  per node, link endpoints that name an existing node *and* port, no self-loops, at most
  one link per port, flow inspection nodes / egress sources / layout entries that name
  existing nodes. Everything semantic (port/link compatibility, bypass, plane separation,
  overlap) is T04's.
- **Planes** default from the node/link type when omitted (`DEFAULT_NODE_PLANE`,
  `DEFAULT_LINK_PLANE`, otherwise `lab_data`); an explicit value always wins.
- **Ordering**: nodes, ports, links, flows and egress rules are stored sorted by ID, so
  listing order never changes equality or the hash.
- **Egress** is default-deny; `default_action` can only be `"deny"`.
- **Multi-member L2 segments** are a node of type `network` with one port per member.
- **Mirroring** (`tap_mirror`): endpoint 1 is a dedicated mirror/SPAN port on the
  *mirrored node* (a switch, `network` segment, router or TAP device), endpoint 2 is the
  receiver (sensor/collector). What is mirrored is node-level: the traffic crossing the
  mirrored node. There is no per-port or per-link mirror selection in schema version 1;
  if that is ever needed, an optional `mirrors: tuple[LinkEndpoint, ...]` on `Link` can
  be added without breaking existing documents. T04 observation-point checks work at
  node granularity.
- **Provider binding** is provider-neutral: `provider` is a free name (`mock`,
  `vcenter`, ...), `adapter`/`version` optionally pin an adapter, and `hints` holds
  provider-specific placement scalars (datastore, folder, port group). No enum of
  providers exists, so adding one needs no domain change. It can never carry commands or
  credentials.
- **Layout** (`CanvasLayout`: per-node `LayoutHint` with `x`, `y` and opaque `extra`;
  sticky `notes`; opaque whole-canvas `view`) is designer state only. It round-trips but is
  in `Topology.hash_exclude`, so it never changes the content hash; `without_layout()`
  strips it. Layout keys must still name real nodes.
- **Serialization**: `to_yaml()` (defaults omitted, `schema_version` always first) and
  `to_json()` round-trip losslessly with an identical hash.

### Structured node settings and node definitions (T39)

- **`Node.config`** is `NodeSettings`: scalars, `SecretRef`s, lists and nested maps (keys are
  `Name`s; `{"ref": "secret://..."}` always parses as a `SecretRef`). The revision-1
  screens (`check_no_secrets`: credential-named keys need a reference, command/script-named
  keys are refused, key-material and over-long strings are refused) apply at **every
  depth**. Limits, checked iteratively on the raw input before validation (so hostile
  nesting costs nothing): `MAX_SETTINGS_DEPTH` = 6 container levels (the top map is level
  1) -> `settings_too_deep`; `MAX_SETTINGS_ENTRIES` = 1000 map entries plus list items at
  all depths, and `MAX_SETTINGS_BYTES` = 64 KiB of compact JSON -> `settings_too_large`. A map key (at any depth) that is not a `Name` gives the single error `invalid_settings_key`, reporting the path of the containing map.
  Errors name only the limit, never a value. Values are deeply immutable (`FrozenDict`,
  tuples). `Topology.variables`, hints and run parameters keep their flat, scalar-or-list
  shape.
- **`NodeDefinition`** (frozen) is the manifest of a definition package: `id` (stable slug,
  e.g. `switch`; registry record IDs `ndf_...` are T43's), `version` (semver), display name,
  `category`, coarse `kind` (a `NodeType`), declared `ports`, `parameter_schema`, default
  resources, health checks, an `EngineDescriptor` (engine name, relative `entry_point`,
  declared `inputs`/`outputs`) and a `status` (`DefinitionStatus`: draft, in_review,
  approved, deprecated). It has no command or credential fields. `digest` is
  `compute_hash()` over everything **except** `status`, so approving or deprecating a
  version never changes the digest that topologies pin; the package digest of T43 (manifest
  plus files) is a separate value carried in the same `ContentHash` form.
- **Parameter schema subset** (`check_parameter_schema`; anything else is rejected, fail
  closed): `type` (string, integer, number, boolean, array, object), `title`,
  `description`, `default`, `enum`, `const`, `minimum`, `maximum`, `minLength`,
  `maxLength`, `pattern` (must compile), `format` (ipv4, ipv6, cidr, hostname, uri),
  `properties`, `required`, `additionalProperties` (boolean only), `items` (one schema),
  `minItems`, `maxItems`; a `pattern` is at most `MAX_SCHEMA_PATTERN_LENGTH` (200) characters and must compile - whoever *evaluates* schemas must use a safe (linear-time or time-limited) matcher; nesting <= `MAX_SCHEMA_DEPTH` (6), <= `MAX_SCHEMA_PROPERTIES`
  (100) per object. Codes: `unsupported_schema_keyword`, `unsupported_schema_type`,
  `unsupported_schema_format`, `invalid_schema`, `schema_too_deep`, `schema_too_large`,
  plus `value_too_long` / `secret_value_forbidden` for `default`/`enum`/`const` values. A
  *property named* `admin_password` is fine in a schema (its value is a reference).
- **`NodeDefinitionPin(id, version, digest)`** is what `Node.definition` holds (optional).
  `digest` must be `sha256:<64 lowercase hex>`; a malformed digest is rejected.
  `NodeDefinition.pin()` builds the matching pin. The pin is part of the node's (and the
  topology's) content hash.
- **`DefinitionLookup`** (Protocol) `resolve(pin) -> DefinitionResolution`. The result is
  always explicit: `DefinitionResolutionStatus` is `approved`, `unknown`, `unapproved`
  (draft or in review), `deprecated` or `digest_mismatch`; `definition` is present unless
  unknown; only `usable` (approved) may drive a new topology. A `DefinitionResolution` refuses any contradiction (approved status with a non-approved or mismatching definition, unknown with a definition, ...). Nothing is substituted and
  `None` is never a failure signal. `classify_definition` is the shared decision helper and
  `StaticDefinitionLookup` an in-memory implementation for tests and built-ins.
- **Open node vocabulary.** `NodeType` stays a small coarse kind for validation rules; the
  label users see is the definition's `display_name`/`category`. **Decision:** firewall,
  WAF and proxy definitions use kind `security_appliance` (role chosen per node:
  `inline_dut` when under test, otherwise `forwarding`/`application`), and workstation uses
  `endpoint`; VM and Docker container use `vm` and `container`. No new `NodeType` members
  were added, so every rule keyed on `NodeType` keeps its meaning and a new kind of node
  never needs a kernel change.

## Roles as data (T39, decision D10)

`RoleRef` is a constrained string identifier: lowercase, starts with a letter, words of
`[a-z0-9_]` joined by dots, at most 64 characters (`trainee`, `platform_admin`,
`acme.soc_lead`). It replaces the closed `Role` enum on `AccessGrantSpec.role`,
`ApprovalRecord.approver_role` and `Principal.roles`. The built-in identifiers remain
(`Role` for the plan §8.1/§11 roles, `PlatformRole` for `platform_admin`,
`scenario_author`, `knowledge_curator`, `viewer`; `BUILTIN_ROLES`, `is_builtin_role`), and a
reference to a built-in role is normalised to its enum member, so `role == Role.TRAINER`
and `.value` keep working. The domain only checks the *shape*: an unknown well-formed
role is valid data that grants nothing until `cyberrange.policy` knows it, and the §11
approver roles are still decided there. `Permission` is a dotted identifier with the shape
of audit actions (`definition.approve`); the catalog lives in `cyberrange.policy`.

## Settings, virtualization and knowledge kinds (T68, amendment A4)

- **Prefixed IDs.** `IdPrefix.VIRTUALIZATION_PLATFORM` (`vpl`) with
  `VirtualizationPlatformId` (`vpl_<alphanumeric>`) identifies a monitored virtualization
  platform (never called a "tenant", decision D21). `IdPrefix.SETTING_CHANGE` (`stg`) with
  `SettingChangeId` (`stg_<alphanumeric>`) identifies a recorded platform setting change.
- **Knowledge Center entry kinds.** `KnowledgeKind` enumerates the four Knowledge Center
  asset kinds of amendment A4.6: `scenario`, `blog`, `presentation`, and `video_demo`.
- **Setting apply classes.** `SettingApply` enumerates when a platform setting change takes
  effect (amendment A4.2): `live` (applied without restart), `restart` (stored now,
  effective on next start), and `deployment` (supplied only from environment or mounted
  deployment files).
- **Audit subjects.** `AuditEvent.subject_type` remains a free-form `Name`, so settings and
  virtualization events require no kernel enum change.

## Lifecycles

`RangeState` (plan §4.3) and `RunState` (plan §9), each described by a `LifecycleSpec`
(`RANGE_LIFECYCLE`, `RUN_LIFECYCLE`) and driven by `StateMachine`, which appends a frozen
`TransitionRecord` (sequence, from, to, time, actor, reason) per transition and raises
`InvalidTransitionError` (state unchanged) for anything else. `StateMachine.restore`
replays a persisted history and raises `InvariantViolationError("corrupt_history")` on
gaps, reordering, foreign records, timestamps that go backwards, or illegal steps.

Primary range transitions: the linear chain Draft → Validating → WaitingForApproval →
Scheduled → Provisioning → Configuring → ReadinessVerification → Active → Expiring →
Teardown → Archived, plus Validating/WaitingForApproval → Draft (rework),
Scheduled → Teardown (cancel), Active → Configuring (legacy reset to checkpoint, kept for
the existing workflow; new code uses Resetting), Active → Teardown (early closeout),
Expiring → Active (extension granted before teardown begins). Decision D14 (T39) adds
`Suspended` and `Resetting`: Active ⇄ Suspended (addresses and reservation are kept),
Active → Resetting → ReadinessVerification (reset to checkpoint, then re-verify
readiness). A Suspended range cannot go straight to Teardown; it resumes first. Degraded
may return to Suspended or Resetting like any other primary state. Stopped remains the
emergency stop: from it only Teardown or Invalid are reachable, so there is no path back to
Active (`test_stopped_has_no_path_back_to_active`). Primary run transitions: the linear
chain Draft → … → Closed.

Exception states, in both lifecycles:

- Degraded, Invalid and Stopped are reachable from every *primary* non-terminal state
  (including the recovery state). Among the exception states only escalation is
  allowed: Degraded → Invalid/Stopped and Invalid ↔ Stopped; nothing returns to Degraded.
- From Degraded: return to the primary state it came from (`resume_state`), or go to
  Invalid, Stopped, or the recovery state.
- From Invalid / Stopped: only the recovery state, or the other of the two (escalation);
  never back to Degraded or a primary state.
- Recovery state: Teardown (range) / Cleaning (run). Terminal: Archived / Closed, with no
  exits.

## Public names

### Errors (`common.errors`)

| Name | Purpose |
|---|---|
| `CyberRangeError` | Base error: `code` (snake_case), `message`, `details`; `to_dict()`. |
| `DomainValidationError` | Input failed validation (`validation_error`). |
| `NotFoundError` | Referenced entity missing or invisible (`not_found`). |
| `ConflictError` | Conflicts with existing state (`conflict`). |
| `IdempotencyConflictError` | Idempotency key reused with a different payload (`idempotency_conflict`). |
| `PocSessionRequiredError` | A POC-charter-bound reservation was used outside the POC services; one class shared by the run controller, lifecycle and routes (`poc_session_required`, a `ConflictError`). |
| `PolicyDeniedError` | Policy denied the action; no override path (`policy_denied`). |
| `UnauthenticatedError` | No valid identity (`unauthenticated`). |
| `InvalidTransitionError` | Illegal lifecycle transition (`invalid_transition`, `unknown_state`). |
| `InvariantViolationError` | Internal invariant broken: bug or tampering (`invariant_violation`). |
| `ImmutableError` | Mutation of an immutable value (`immutable`); also a `TypeError`. |

### Clock (`common.clock`)

| Name | Purpose |
|---|---|
| `Clock` | Protocol: `now()` (aware UTC) and `sleep(seconds)`. |
| `SystemClock` | Real clock; the only reader of wall-clock time. |
| `FixedClock` | Deterministic test clock: `advance`, `set`, recorded `sleep`/`sleeps`. |
| `DEFAULT_EPOCH` | Start time of a `FixedClock` (2026-01-01T00:00Z). |
| `ensure_utc` | Convert an aware datetime to UTC; naive datetimes are rejected. |

### IDs (`common.ids`)

| Name | Purpose |
|---|---|
| `IdFactory` | Protocol: `new_id(prefix) -> "<prefix>_<suffix>"`. |
| `SequentialIdFactory` | Deterministic per-prefix counters (`run_000001`); thread-safe. |
| `RandomIdFactory` | 80-bit random suffix (CSPRNG, or a seeded `random.Random`). |
| `IdPrefix` | Registered prefixes (`top`, `rev`, `res`, `rng`, `run`, `cor`, `evt`, ..., `vpl`, `stg`). |
| `EntityId` | Field type: any well-formed prefixed ID. |
| `TopologyId` | Field type: `top_` ID. |
| `RevisionId` | Field type: `rev_` ID. |
| `ReservationId` | Field type: `res_` ID. |
| `RangeId` | Field type: `rng_` ID. |
| `RunId` | Field type: `run_` ID. |
| `CorrelationId` | Field type: `cor_` ID. |
| `AuditEventId` | Field type: `evt_` ID. |
| `ApprovalId` | Field type: `apr_` ID. |
| `ScenarioId` | Field type: ID with the `scn_` prefix. |
| `InstanceId` | Field type: ID with the `ins_` prefix. |
| `NodeDefinitionId` | Field type: ID with the `ndf_` prefix. |
| `ConnectionId` | Field type: ID with the `con_` prefix. |
| `LibraryEntryId` | Field type: ID with the `lib_` prefix. |
| `AssetId` | Field type: ID with the `ast_` prefix. |
| `UserId` | Field type: ID with the `usr_` prefix. |
| `SessionId` | Field type: ID with the `ssn_` prefix. |
| `RoleId` | Field type: ID with the `rol_` prefix. |
| `VirtualizationPlatformId` | Field type: ID with the `vpl_` prefix (`IdPrefix.VIRTUALIZATION_PLATFORM`). |
| `SettingChangeId` | Field type: ID with the `stg_` prefix (`IdPrefix.SETTING_CHANGE`). |
| `prefixed_id` | Build a field type accepting only IDs with a given `IdPrefix`. |
| `is_entity_id` | True if a string is a well-formed ID (optionally with a prefix). |
| `id_prefix` | Prefix of a well-formed ID; malformed IDs raise. |

### Hashing (`common.hashing`)

| Name | Purpose |
|---|---|
| `canonical_json` | Compact, key-sorted, type-strict JSON text of a value or model. |
| `canonical_hash` | `sha256:<hex>` of `canonical_json`; honours `hash_exclude` and `exclude=`. |
| `hash_bytes` | `sha256:<hex>` of raw bytes (artifact content). |
| `is_content_hash` | True for a well-formed `sha256:<hex>` string. |
| `derive_key` | Deterministic `<namespace>:<32 hex>` key from parts (idempotency keys). |
| `ContentHash` | Field type: `sha256:<64 hex>`. |

### Models and field types (`common.model`)

| Name | Purpose |
|---|---|
| `DomainModel` | Frozen, extra-forbid base: `parse`, `from_yaml`, `from_json`, `to_data`, `to_yaml`, `to_json`, `evolve`, `compute_hash`. |
| `FrozenDict` | Immutable `dict` subclass used for mapping fields. |
| `FrozenMap` | Field type: `dict[K, V]` stored deeply frozen. |
| `freeze` | Recursively turn dicts into `FrozenDict` and lists into tuples. |
| `JsonData` | Field type: immutable JSON-like data (ints within ±`MAX_SAFE_INTEGER`). |
| `SafeInt` | Field type: strict int within ±(2^53−1). |
| `FloatOnly` | Field type: strict float that rejects ints instead of rounding them. |
| `MAX_SAFE_INTEGER` | 2^53−1, JavaScript's largest exactly representable integer. |
| `UtcDatetime` | Field type: aware datetime normalised to UTC (naive rejected). |
| `utc_iso` | ISO-8601 UTC text matching the canonical-JSON datetime format. |
| `Name` | Field type: short human identifier (node/link IDs, tenants, principals). |
| `PortName` | Field type: port/interface name (may contain `/`). |
| `Text` | Field type: free text up to 4000 characters. |
| `IdempotencyKey` | Field type: caller- or plan-supplied idempotency key. |

### Secrets (`common.secret_refs`)

| Name | Purpose |
|---|---|
| `SecretRef` | Opaque `secret://...` pointer; the only way a model refers to a secret. |
| `ConfigScalar` | Field type: str / `SafeInt` / `FloatOnly` / bool / None (strict). |
| `ConfigValue` | Field type: scalar, tuple of scalars, or `SecretRef`. |
| `check_no_secrets` | Pydantic after-validator rejecting secret values and command keys. |
| `find_forbidden_content` | `(code, path)` for every forbidden key/value, stably ordered. |
| `is_secret_key` | True if a key names a credential (`password`, `apiKey`, `wg_psk`, ...). |
| `is_command_key` | True if a key would carry a command or script. |
| `is_secret_ref` | True for a `SecretRef` or `secret://` string. |
| `MAX_FREEFORM_STRING_LENGTH` | Maximum length (4096) of a free-form string value. |
| `looks_like_secret_value` | Heuristic for PEM blocks and WireGuard-style keys. |

### Serialization (`common.serialization`)

| Name | Purpose |
|---|---|
| `load_yaml` | Safe YAML loading; size limit, anchors/aliases, duplicate keys and syntax errors raise. |
| `load_json` | JSON loading; size limit, duplicate keys, NaN/Infinity and syntax errors raise. |
| `DEFAULT_MAX_DOCUMENT_BYTES` | Default document byte limit (1 MiB). |
| `check_document_size` | Reject text/bytes over a byte limit before parsing. |
| `dump_yaml` | Block-style YAML dump preserving key order. |
| `validation_error_from_pydantic` | Translate `pydantic.ValidationError` without echoing input. |

### Enums (`enums`)

| Name | Purpose |
|---|---|
| `Plane` | management, control, lab_data, access, evidence, external_poc. |
| `NodeType` | vm, container, network, router, switch, security_appliance, traffic_source, target_workload, sensor, collector, access_gateway, jump_host, database, endpoint, external_enclave. |
| `NodeRole` | generator, traffic_sink, inline_dut, passive_sensor, endpoint, application, database, jump_host, collector, access_gateway, controller, forwarding, external_enclave. |
| `LinkType` | l2_segment, routed, inline_forwarding, tap_mirror, oob_management, encrypted_site_to_site. |
| `PortType` | data, management, mirror, tunnel, access, telemetry. |
| `ControlClass` | ids, ips, firewall_ngfw, database_firewall, edr. |
| `SafetyClass` | standard_training < controlled_validation < live_fire_poc < prohibited; `rank`, `most_restrictive`. |
| `Role` | Built-in range roles (still valid `RoleRef` values): trainee, trainer, evaluator, vendor_operator, range_operator, tenant_admin, auditor, plus §11 approvers template_owner, test_owner, security_approver, network_approver. |
| `EvidenceValidity` | valid, invalid, partial, failed. |
| `ApprovalStatus` | pending, approved, rejected, expired, revoked. |
| `AdapterFamily` | compute, network, physical_lab, access, traffic_attack, telemetry. |
| `RunPhase` | health_check, baseline, stimulus, recovery, cooldown (`order`). |
| `ResourceKind` | physical_dut, generator_port, license, appliance_interface. |
| `AccessKind` | user_vpn, jump_host, site_to_site, vendor_management. |
| `VpnProtocol` | wireguard, openvpn. |
| `TransportProtocol` | tcp, udp, icmp, any. |
| `PrincipalKind` | user, service. |
| `Visibility` | private, shared, tenant, platform. |
| `HealthStatus` | healthy, degraded, down, unknown. |
| `KnowledgeKind` | Knowledge Center entry kind (amendment A4.6): `scenario`, `blog`, `presentation`, `video_demo`. |
| `SettingApply` | Platform setting apply class (amendment A4.2): `live`, `restart`, `deployment`. |

### Identity (`identity`)

| Name | Purpose |
|---|---|
| `Principal` | Authenticated actor: id, tenant, kind, roles (`RoleRef`, ≥ 1), projects; `has_role`. |
| `RoleRef` | Field type: role identifier (lowercase dotted/underscore words, ≤ 64); built-ins normalise to their enum member. |
| `PlatformRole` | Built-in platform roles: platform_admin, scenario_author, knowledge_curator, viewer. |
| `BUILTIN_ROLES` | Every built-in role identifier (`Role` plus `PlatformRole`). |
| `is_builtin_role` | True for a built-in role identifier. |
| `Permission` | Field type: dotted permission identifier with the shape of audit actions. |
| `ROLE_REF_PATTERN` | Regex behind `RoleRef`. |
| `ROLE_REF_MAX_LENGTH` | Maximum `RoleRef` length (64). |
| `PERMISSION_PATTERN` | Regex behind `Permission` (same as `ACTION_PATTERN`). |
| `PERMISSION_MAX_LENGTH` | Maximum `Permission` length (120). |

### Node definitions and settings (`definition`, `definition_ref`, `settings`)

| Name | Purpose |
|---|---|
| `NodeDefinition` | Frozen definition manifest; `digest` (excludes status), `pin()`, `has_port`. |
| `NodeDefinitionPin` | Reference to one definition version: ID, version, digest (`ContentHash`). |
| `DefinitionVersion` | Field type: semantic version of a definition. |
| `DefinitionStatus` | draft, in_review, approved, deprecated. |
| `DefinitionPort` | A port a definition declares. |
| `DefaultResources` | Default vCPU, memory and storage of a definition. |
| `EngineDescriptor` | Engine name, relative entry point, declared inputs and outputs. |
| `EntryPoint` | Field type: relative path inside a definition package. |
| `ParameterSchema` | Field type: parameter schema in the documented JSON Schema subset. |
| `check_parameter_schema` | Raises unless a schema stays inside the subset (structured codes). |
| `SUPPORTED_SCHEMA_KEYWORDS` | The allowed schema keywords. |
| `SUPPORTED_SCHEMA_TYPES` | The allowed schema `type` values. |
| `SUPPORTED_SCHEMA_FORMATS` | The allowed schema `format` values. |
| `MAX_SCHEMA_DEPTH` | Maximum schema nesting (6). |
| `MAX_SCHEMA_PATTERN_LENGTH` | Maximum schema `pattern` length (200); evaluators must use a safe matcher. |
| `resolution_status` | The single status consistent with a pin and a stored definition. |
| `MAX_SCHEMA_PROPERTIES` | Maximum properties per schema object (100). |
| `DefinitionLookup` | Protocol: `resolve(pin) -> DefinitionResolution`. |
| `DefinitionResolution` | Explicit lookup outcome: pin, status, definition (absent if unknown); `usable`. |
| `DefinitionResolutionStatus` | approved, unknown, unapproved, deprecated, digest_mismatch. |
| `classify_definition` | Builds the resolution for a pin from what a store holds. |
| `StaticDefinitionLookup` | In-memory `DefinitionLookup`. |
| `NodeSettings` | Field type for `Node.config`: nested, immutable, limited, secret/command-screened. |
| `NodeSetting` | One settings value: scalar, `SecretRef`, list or nested map. |
| `check_settings_limits` | Depth/size/byte limit check run before validation. |
| `MAX_SETTINGS_DEPTH` | Maximum settings nesting (6). |
| `MAX_SETTINGS_ENTRIES` | Maximum settings entries at all depths (1000). |
| `MAX_SETTINGS_BYTES` | Maximum settings size as compact JSON (64 KiB). |

### Topology (`topology`)

| Name | Purpose |
|---|---|
| `Topology` | The range topology; structural validation, queries, `without_layout`. |
| `Node` | Node with the plan §4.2 attributes. |
| `Port` | Typed port: type, speed, address, VLAN. |
| `Link` | Typed link between exactly two ports; `touches`, `other_end`. |
| `LinkEndpoint` | `node` + `port`; accepts `"node:port"` shorthand. |
| `ImageRef` | Image/firmware name, version, kind, optional checksum. |
| `PlacementConstraints` | Site, physical device, adapter family, capacity, isolation tier, labels. |
| `HealthCheck` | Declarative probe (icmp/tcp/http/agent/adapter); never a command. |
| `StaticRoute` | Destination prefix and optional next hop on a link. |
| `ProviderBinding` | Provider-neutral realisation hint for a node or link. |
| `ExpectedFlow` | Declared source-role → target-role flow with required inspection node. |
| `EgressRule` | One explicit egress allowance with justification. |
| `EgressPolicy` | Default-deny egress plus explicit allowances. |
| `CanvasLayout` | Designer state (per-node hints, notes, view); excluded from the hash. |
| `LayoutHint` | Per-node `x`, `y` and opaque `extra`. |
| `CanvasNote` | Sticky note on the canvas. |
| `OpaqueHints` | Field type: opaque JSON-like map, still secret/command-checked. |
| `ConfigMap` | Field type: `Name → ConfigValue`, secret/command-checked. |
| `PortNumber` | Field type: 1–65535. |
| `VlanId` | Field type: 1–4094. |
| `TOPOLOGY_SCHEMA_VERSION` | Current topology schema version (1). |
| `DEFAULT_NODE_PLANE` | Plane for a node type when `plane` is omitted. |
| `DEFAULT_LINK_PLANE` | Plane for a link type when `plane` is omitted. |

### Reservation (`reservation`)

| Name | Purpose |
|---|---|
| `Reservation` | Owner, tenant, window, quota, locks, access grants, approval, expiry, correlation ID, idempotency key; `extend_to(new_end)` returns a new reservation with a later end and the same IDs. |
| `TimeWindow` | Half-open UTC `[start, end)`; `overlaps`, `contains`, `covers`, `duration`. |
| `ResourceLock` | Claim on a DUT/port/licence for a window; `conflicts_with`. |
| `QuotaRequest` | Requested (or limit) resources; `exceeding`, `plus`. |
| `AccessGrantSpec` | Requested grant: one principal, kind, protocol, target nodes (never role-derived routes). |
| `ExpiryPolicy` | Grace period, warning lead time, maximum extensions. |

### Run manifest (`manifest`)

| Name | Purpose |
|---|---|
| `RunManifest` | Frozen run record; `compute_hash` (excludes approvals/signature), `signing_hash` (excludes signature), `with_approvals`, `with_signature`. |
| `RevisionRef` | Pinned revision: ID, number, content hash. |
| `AdapterPin` | Adapter name, version, family, capability-manifest hash. |
| `ProfilePin` | Profile reference (identifiers only) for a pinned adapter. |
| `RunLimits` | Safety budgets; duration always bounded. |
| `PolicyRef` | Policy bundle version and hash. |
| `ApprovalRecord` | Approval bound to the manifest content hash (`subject_hash`). |
| `RunSchedule` | Window plus ordered phase plan that must fit inside it. |
| `PhasePlan` | One phase and its duration. |
| `ManifestSignature` | Algorithm, signing key `SecretRef`, hex signature value. |

### Lifecycles (`lifecycle`)

| Name | Purpose |
|---|---|
| `RangeState` | Range lifecycle states (plan §4.3, plus suspended and resetting from D14). |
| `RunState` | Run lifecycle states (plan §9). |
| `LifecycleSpec` | Transition table + exception rules; `targets`, `is_legal`. |
| `RANGE_LIFECYCLE` | The range `LifecycleSpec`. |
| `RUN_LIFECYCLE` | The run `LifecycleSpec`. |
| `StateMachine` | Lifecycle instance with append-only history; `transition`, `restore`. |
| `TransitionRecord` | Frozen record of one transition. |
| `range_state_machine` | New range `StateMachine` for a subject. |
| `run_state_machine` | New run `StateMachine` for a subject. |

### Audit (`audit`)

| Name | Purpose |
|---|---|
| `AuditEvent` | Frozen event: id, timestamp, actor, action, subject, tenant, correlation ID, outcome, details; `AuditEvent.new(clock=, ids=, ...)`. |
| `AuditOutcome` | success, failure, denied. |
| `AuditSink` | Protocol: `emit(event)`; implementations never drop or alter events. |
| `NullAuditSink` | Discards events. |
| `RecordingAuditSink` | Thread-safe in-memory sink for tests; `events`, `actions`, `find`. |
| `AuditAction` | Field type: dotted lowercase action, e.g. `reservation.create`. |
| `AuditDetails` | Field type: frozen JSON details, secret-checked. |
| `ACTION_PATTERN` | Regex behind `AuditAction`. |
