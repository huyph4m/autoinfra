# Daily health check

Plan §12: control plane, site agents, VPN, capacity pools, expiring credentials, adapters,
time synchronization, collector reachability, orphaned resources.

Owner: platform and SRE. Time: before service hours. Record the result in the shift log.

## 1. Is the API up?

```bash
curl -sS "$API/health"
```

`status: ok` and the policy version you expect. This route needs no identity and says nothing
else; it only proves the process answers.

## 2. Run the health check

```bash
cyberrange health
```

Exit `0` means no check failed (warnings are allowed and are listed). Exit `1` lists the failed
checks in `failed`. Read `checks` for the detail. What each one means and what to do:

| Check | A failure or warning means | Do this |
|---|---|---|
| `policy`, `inventory` | the bundle or inventory did not load | the API will not start either; fix the file, restart |
| `storage` (warn) | the process uses in-memory storage, so it sees no real state and the other checks are vacuous | set `CYBERRANGE_STORAGE=sqlite` and `CYBERRANGE_DATA_DIR` to the API's data directory, then re-run |
| `adapter:<site>:<name>` | the adapter reports degraded (warn) or unhealthy (fail) | read its detail; for an ESXi site check vCenter reachability and the service account; do not start events on the site until it is healthy |
| `adapter_families:<site>` (warn) | the inventory declares a family no adapter provides | plans that need it are refused at compile time; fix the inventory or compose the adapter |
| `capacity:<site>` | no free vCPU for the next four hours (fail) or a maintenance conflict (warn) | tell the event leads; do not accept reservations |
| `reservation_expiry` | a reservation is still held past its expiry: the expiry sweep did not run | run the expiry job, then re-check; the IDs are in the detail |
| `access_grants` | a grant is active past its expiry (fail) or expires within the hour (warn) | list the grants (below); a stale grant is a violation, revoke it |
| `ranges` (warn) | a range is waiting in teardown or expiring: a previous teardown stopped | see step 3 and the closeout runbook |
| `audit_chain` | the audit chain is broken at the sequence named | treat as a security incident: stop, preserve the data directory, escalate |
| `orphans` | provider truth and the control plane disagree (step 3) | step 3 |

List the grants of a reservation (your own, or all of them with an oversight role):

```bash
curl -sS "$API/reservations/$RESERVATION_ID/access-grants" -H "$AUTH"
```

## 3. Reconcile: orphaned and missing resources

```bash
cyberrange reconcile
```

Report only. It compares what the provider holds against what the control plane recorded, per
site, and never deletes anything. Exit `1` means a finding:

- **orphan**: a resource owned by a reservation the control plane no longer tracks, or owned
  by a tracked reservation but not recorded in its receipts. Find the reservation:

  ```bash
  curl -sS "$API/reservations/$RESERVATION_ID" -H "$AUTH"
  ```

  If it is still held, tear its range down through the API, which removes only what belongs to
  it (`POST /ranges/$RANGE_ID/teardown`), then reconcile again. If the reservation is already
  released or unknown, nothing in the platform will remove the object: raise an incident, and
  have a vCenter administrator remove the objects named for that reservation after confirming
  nobody is using them. Never remove anything that is not named for a reservation.
- **missing**: a recorded resource is gone. On the in-memory mock provider this is expected
  after a restart. On a real site it means someone changed vCenter by hand; investigate before
  the next event.

To reconcile one range from the API (also report-only):

```bash
curl -sS -X POST "$API/ranges/$RANGE_ID/reconcile" -H "$AUTH"
```

## 3b. Check live instances, saved connections, and integration probes

```bash
cyberrange instances list
cyberrange connections list
cyberrange definitions list --status approved
curl -sS "$API/integrations" -H "$AUTH"
```

Verify that every enabled external integration reports `status: healthy` and that no instance is
unexpectedly sitting in `degraded`, `invalid`, or `teardown` (if one is, follow
[Stuck instance](stuck-instance.md); if `reconcile` reported drift, follow
[Orphan clean-up](orphan-cleanup.md)).

## 4. What the tooling cannot see

`cyberrange health` lists these in `not_checked`. Check them by hand every day:

- time synchronization of the real hosts and the evidence collectors (drift beyond the
  threshold invalidates a run's phase, so catch it before an event);
- VPN gateway reachability and its certificate and key expiry;
- real collector reachability from the evidence zone;
- the physical appliance pool: firmware, licences, cabling.

## 5. Record

Note the date, the exit codes of `health` and `reconcile`, the failed or warned checks, and who
was told. A health check with an unexplained failure is not a pass.
