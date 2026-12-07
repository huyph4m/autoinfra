# IaC runner runbook (T52)

Package: `src/cyberrange/iac/`. Decisions: D7(b)(d). Safety invariants 10 to 13.

## What runs by default

Only the simulated engine. It parses `iac/*.sim.yaml` in an approved node definition and
changes an in-memory (or injected) simulated infrastructure. No process is started and no
socket is opened. Default gates never touch a live engine.

## What a run checks, in order

1. Idempotency: the same request hash returns the recorded receipt.
2. A destroy with no recorded state is a no-op (nothing is verified, nothing is touched).
3. The definition is approved, not deprecated (a destroy accepts deprecated), its files
   re-hash to the pinned digest, the approver differs from the author, and the binding
   matches the definition.
4. The engine exists; for a live engine the live gate allows the connection id and the
   connection type matches.
5. A capacity slot is taken; a private 0700 work directory is created and the files are
   re-hashed from disk before the engine starts.
6. Plan, then apply (or destroy from stored state). State and receipt are saved, an audit
   event is emitted, the work directory is removed. For OpenTofu, `tofu show -json` is parsed
   immediately after `tofu plan` and fails closed with `plan_unreadable` before `apply` if the
   plan summary cannot be read or is malformed JSON. The plan summary extracts VLANs, planes,
   NIC-to-port-group attachments (`network_interface` / `network_id`), and guest routes
   (`ipv4_gateway`, `ipv6_gateway`, `routes`) so unapproved uplink bindings
   (`uplink_not_approved`) and unapproved egress routes (`route_not_approved`) are rejected at
   plan time before any provider mutation (T57 Finding 3).
7. A time-out or cancellation of an apply is compensated by a destroy from the partial state.

## Engine rule set (`EngineRules`, package rule `iac-engine-rules`)

- OpenTofu: no `local-exec` or `remote-exec` provisioners; no `external` or `http` data
  sources; providers on the allow-list with an exact `= x.y.z` pin and declared; modules
  only from local paths.
- Ansible: no shell, command, raw, script or expect modules; no local connection and no
  `delegate_to` localhost; collections on the allow-list with pinned requirements.
- Compose: no privileged containers, host network, pid or ipc, devices, `cap_add` of
  SYS_ADMIN or ALL, unconfined security profiles, bind or host-path volumes, or unpinned
  images.
- An unknown engine name is a finding. Findings name the file in `path` and the line in
  the message.

The API wires the rules in `api/services.py` through `DefinitionRegistry(rules=...)`.

## Output conventions

- OpenTofu: declared outputs are read from `tofu output -json`.
- Ansible: the playbook writes `cr-outputs.json` in the work directory.
- Compose: the runner reads `outputs.json` written by the helper service or the entry point.
- Teardown for Ansible and Compose uses the `*.destroy.yaml` file next to the entry point.
- Recognised output names: `management_address`, `console_reference`,
  `credential_reference` (a `secret://` reference, never a value).

## Enabling live engines (owner action)

Nothing is live unless all of these are set by the site owner:

| Variable | Meaning |
|---|---|
| `CYBERRANGE_LIVE_IAC=1` | Master switch. Anything else is off. |
| `CYBERRANGE_IAC_OPENTOFU_BIN` | Absolute path of `tofu` (1.8.x). |
| `CYBERRANGE_IAC_ANSIBLE_BIN` | Absolute path of `ansible-playbook` (2.17.x). |
| `CYBERRANGE_IAC_COMPOSE_BIN` | Absolute path of `docker` (compose v2). |
| `CYBERRANGE_IAC_*_SHA256` | Required 64-character lowercase hex sha256 pin of each configured binary. |
| `CYBERRANGE_IAC_PROVIDER_MIRROR` | Local directory used as the provider mirror. |
| `CYBERRANGE_IAC_CONNECTIONS` | Comma-separated connection ids the live gate allows. |
| `CYBERRANGE_IAC_WORKDIR_ROOT` | Parent of per-run work directories (owner-only). |
| `CYBERRANGE_IAC_STATE_DIR` | Engine state directory (owner-only, secret material). |

Binary checks run on every run: absolute path, not world-writable, required sha256 digest, and the
version line prefix. A failed check refuses the run before any process starts.

### Adding an engine binary and its provider mirror

1. Install the binary at a root-owned absolute path; make it not group or world writable.
2. Record its sha256 and set `CYBERRANGE_IAC_<ENGINE>_SHA256`.
3. For OpenTofu, populate the mirror (`tofu providers mirror <dir>` on a connected build
   host), copy it to the worker host, and set `CYBERRANGE_IAC_PROVIDER_MIRROR`. The worker
   resolves providers from the mirror only; there is no registry access.
4. Add the provider to `DEFAULT_ALLOWED_PROVIDERS` (or the rule set you construct) with the
   exact pinned version, and publish a definition that uses it.

### Worker network reach

The worker is a child process in its own session and process group, with a scrubbed
environment, no shell, and bounded, redacted output. It does not sandbox the file system or
the network. Run the worker host so that it can reach only the connection endpoint (vCenter
or the container host) and nothing else. Network confinement is a host or firewall control.

## Credentials

A connection credential is resolved lazily and handed to the child only through its
environment. It is never in argv, logs, receipts, events, errors or the API. Engine state
is secret material: it is stored per tenant and instance, never returned. At-rest
encryption of the state directory is the volume's job (encrypted filesystem).

## Recovering an instance whose state is lost

Destroy acts only on that instance's recorded state, so with state lost the runner cannot
safely destroy anything: a destroy is a no-op.

1. Do not re-apply; that would create a second set of resources.
2. Identify the resources from the reservation receipts and the platform inventory.
3. Remove them with the platform's own tooling, by hand, under change control.
4. Record the manual action in the audit trail and release the reservation.

## Live tests

Default `pytest` skips them (`-rs` shows 2 skipped). To run:

```bash
CYBERRANGE_LIVE_IAC=1 python -m pytest -m live_iac tests/iac/test_live_real.py -rs
```

with the variables above plus `CYBERRANGE_IAC_LIVE_PACKAGE`, `CYBERRANGE_IAC_LIVE_CONNECTION`,
`CYBERRANGE_IAC_LIVE_ENDPOINT`, `CYBERRANGE_IAC_LIVE_USERNAME`,
`CYBERRANGE_IAC_LIVE_CREDENTIAL_VAR` (the name of a variable holding the secret) and
optionally `CYBERRANGE_IAC_LIVE_PARAMETERS` (JSON).
