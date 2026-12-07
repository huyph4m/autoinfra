# Runbook: vCenter under IaC (opt-in live run)

Default gates never touch a vCenter or an engine binary. This run does, only for the area the
owner configures.

## Prerequisites

- The live vCenter smoke prerequisites (`docs/runbooks/live-vcenter-smoke.md`): exactly one
  site in `CYBERRANGE_ESXI_REAL_SITES`, `CYBERRANGE_INVENTORY_FILE`, the credential variables,
  the `esxi` extra (pyVmomi), `CYBERRANGE_LIVE_VCENTER=1`.
- The IaC live configuration (`docs/runbooks/iac.md`): `CYBERRANGE_LIVE_IAC=1`, the OpenTofu
  binary path and its SHA-256 pin (`CYBERRANGE_IAC_OPENTOFU_SHA256`; **the pin is now
  required** for live runs), `CYBERRANGE_IAC_CONNECTIONS`, the work directory root and the
  state directory (state is secret material; keep it private to the worker).
- This run's own variables:
  - `CYBERRANGE_LIVE_VCENTER_IAC=1` (opt-in)
  - `CYBERRANGE_LIVE_VCENTER_CONNECTION` (a connection ID the IaC gate allows)
  - `CYBERRANGE_LIVE_VCENTER_CONNECTION_VERSION` (secret version, default 1)
  - `CYBERRANGE_LIVE_HOLDING_NETWORK` (the owner's holding network)
  - `CYBERRANGE_LIVE_IAC_TEMPLATE` (the VM template to clone)

## Scope

The run uses only the folder, resource pool and VLAN range the owner configured in the
inventory. Every object it creates carries the reservation tag and is recorded in receipts;
teardown acts only on those. Objects found in the area without the tag are reported and never
removed. Run: `python -m pytest tests/e2e/test_live_vcenter_iac.py -o addopts=""`.

## Assertions

Identical to the default-gate fake-vCenter test (launch, suspend, resume, reset, teardown,
nothing left behind). Teardown runs in recorded step order: port-binding detachment precedes
port-group destruction, which precedes VLAN pool release (VM NICs are removed with the VM
destroy).

## Failure handling

- Gate skipped: the skip reason names the first missing piece.
- Failed engine destroy: compensation deletes by receipt; check the report for leftovers and
  remove them in vCenter by hand only after confirming the reservation tag.
- Foreign objects in the area: leave them; tell the owner.

## Status

The live path has not been run by the project: the OpenTofu configuration and the
`holding_network` handling are unverified against a real vCenter.
