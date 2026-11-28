# Pre-event readiness

Plan §12: scope, approvals, topology and product baseline, traffic limits, target health,
evidence path, bypass and stop control, operator contacts. Run it for a training event or a
POC session, ideally the working day before and again an hour before.

## 1. Scope and approvals

- The event has an approved topology revision and an approved reservation. Check both:

  ```bash
  curl -sS "$API/revisions/$REVISION_ID" -H "$AUTH"
  curl -sS "$API/reservations/$RESERVATION_ID" -H "$AUTH"
  ```

  The revision must be `approved` (immutable) and the reservation `held` with approval status
  approved and a window that covers the event plus setup.
- A POC additionally needs an approved charter (security and network approvers) bound to the
  reservation. Nothing is provisioned for an unapproved charter:

  ```bash
  curl -sS "$API/poc/charters/$CHARTER_ID" -H "$AUTH"
  ```

## 2. Topology and product baseline

Validate the topology document that was approved, and compare it with the document you intend
to run. They must be the same unless a change was reviewed:

```bash
cyberrange validate "$TOPOLOGY"
cyberrange diff "$TOPOLOGY_OLD" "$TOPOLOGY_NEW" --exit-code # expect-exit: 1
```

`diff --exit-code` exits `1` when the documents differ, so a clean readiness check expects `0`
here; the example shows two files that differ. Compile the plan as a dry run to see what
provisioning will do, with nothing provisioned:

```bash
cyberrange compile "$TOPOLOGY" --dry-run
```

Read `steps`, `allocations` and `connectivity.prohibited`: the prohibited paths are what the
range must *not* allow, and they are checked after provisioning.

## 3. Traffic limits

Resolve the test cases the event will use against the reservation and read the plan: the
engines chosen and why, the rate caps, the phases, the expected telemetry, and whether approval
is needed. A case that comes back `rejected` or `needs_authoring` cannot be run; do not look
for a way around it.

```bash
curl -sS -X POST "$API/testcases/$TEST_CASE/resolve" -H "$AUTH" -H "Content-Type: application/json" -d '{"reservation_id": "RESERVATION_ID"}'
```

The run needs approvals bound to its manifest hash; line up the approvers now.

## 4. Target health and the evidence path

Rehearse the whole path on the simulated provider with the same template and test case. It
provisions, runs, writes an evidence package, verifies it, tears down, and checks that nothing
is left, in under a minute:

```bash
cyberrange scenario run --template inline-dut --test-case tcs_ipsBaselineHttp --out "$OUT"
```

Then verify the package it wrote, the same way you will verify the real one:

```bash
cyberrange verify "$ARCHIVE"
```

This proves the platform's own evidence path works. It does not prove your site's collectors
can reach the evidence zone: confirm that by hand (see the daily health check).

When the range is provisioned for the event, check readiness and the target health before the
first run:

```bash
curl -sS "$API/ranges/$RANGE_ID" -H "$AUTH"
curl -sS -X POST "$API/ranges/$RANGE_ID/reconcile" -H "$AUTH"
```

The range must be `active`, with a recorded checkpoint (so it can be reset), and the
reconciliation must be clean. For a POC, an operator records the product baseline readings and
the gate must pass before any negative stimulus:

```bash
curl -sS "$API/poc/reservations/$RESERVATION_ID/gate" -H "$AUTH"
```

## 5. Bypass and stop control

- For an inline product, the charter records the agreed fail mode and the bypass test. The
  enforcement gate stays closed until the bypass behaviour has been observed:

  ```bash
  curl -sS "$API/poc/reservations/$RESERVATION_ID/gate?stage=enforcement" -H "$AUTH"
  ```

- Name the people who may stop a run, and have each confirm they can reach the stop control
  (`POST /runs/$RUN_ID/stop`, see the emergency runbook). A stop authority who has never used
  it is not ready.

## 6. Contacts

Write down, in the event log, the on-call operator, the security contact, the site network
contact and, for a POC, the vendor contact. This is manual; nothing in the platform stores it.

## Go or no-go

Go only if: the revision and reservation are approved, the dry-run compile and the rehearsal
exit `0`, the range is active with a clean reconcile, every case you will run resolved without
fallback, stop authorities are named and reachable, and the daily health check was clean. Any
other state is a no-go until someone with authority accepts the risk in writing.
