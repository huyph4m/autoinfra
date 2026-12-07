# Stuck instance

Owner: range operations and SRE. Use when an instance stays in `launching`, `provisioning`,
`resetting`, `expiring`, or `teardown`, or enters `degraded` / `invalid` after an adapter or IaC
engine failure.

Safety invariants: **3** (never destroy outside the run manifest), **4** (idempotency),
**7** (revoke access before releasing addresses), **12** (engine state is per-instance secret
material).

## 1. Inspect live instances and run an expiry pass

List non-archived instances and run one deterministic expiry sweep to check whether normal
window expiry advances cleanly:

```bash
cyberrange instances list
cyberrange instances sweep
```

Inspect the stuck instance's summary, per-node timeline, and execution history over the API:

```bash
curl -sS "$API/instances" -H "$AUTH"
curl -sS "$API/instances/$INSTANCE_ID" -H "$AUTH"
curl -sS "$API/instances/$INSTANCE_ID/status" -H "$AUTH"
curl -sS "$API/instances/$INSTANCE_ID/executions" -H "$AUTH"
```

Or inspect the instance directly from the operator CLI on the service host:

```sh
cyberrange instances get "$INSTANCE_ID" --tenant "$TENANT"
```

Check `timeline` for the failing `step_id`, `operation`, and `error_code`, and verify that the
target site integration is reachable (`GET /integrations`) before retrying teardown.

## 2. Attempt standard idempotent teardown first

Standard teardown revokes active VPN sessions and access grants first (invariant 7), runs IaC
destroy and provider deletion only on resources recorded in the reservation's receipts
(invariant 3), and releases IP/VLAN allocations and the reservation once reconciliation is clean:

```bash
curl -sS -X POST "$API/instances/$INSTANCE_ID/teardown" -H "$AUTH" -d '{}'
```

Or via the CLI:

```sh
cyberrange instances teardown "$INSTANCE_ID" --tenant "$TENANT" --reason "recover stuck instance"
```

## 3. Force clean-up when an underlying object was already removed

If standard teardown cannot complete because an external failure left a workflow wedged and you
hold `range_operator` / `tenant_admin` rights, invoke explicit force clean-up (requires typing the
exact instance ID in `confirm` so another instance can never be targeted by mistake):

```bash
curl -sS -X POST "$API/instances/$INSTANCE_ID/force-cleanup" -H "$AUTH" \
  -d '{"reason": "stuck workflow recovery", "confirm": "ins_000001"}'
```

Or from the CLI with `--force`:

```sh
cyberrange instances teardown "$INSTANCE_ID" --tenant "$TENANT" --force \
  --reason "stuck workflow recovery"
```

## 4. Verify zero residual state

Reconcile the deployment and verify health is clean:

```bash
cyberrange reconcile
cyberrange health
```

If `reconcile` still reports residual provider objects for the released reservation, proceed to
[Orphan clean-up](orphan-cleanup.md).
