# Closeout

Plan §12: capture evidence, score, preserve or sanitize artifacts per policy, reset or tear
down, revoke access, remove temporary POC connectivity, reconcile, and document lessons
learned. Teardown revokes access before it releases addresses and removes workloads; it never
erases evidence.

## 1. Capture evidence and score

For every run of the event, check that the evidence verifies and read its validity:

```bash
curl -sS "$API/runs/$RUN_ID/evidence" -H "$AUTH"
curl -sS "$API/runs/$RUN_ID/scorecard" -H "$AUTH"
```

The validity is `valid`, `partial`, `invalid` or `failed`; there is no pass or fail. Anything
other than `valid` is reported as it is, with the missing sources it names. Export the package
and verify the copy you will keep:

```bash
curl -sS "$API/runs/$RUN_ID/evidence/export" -H "$AUTH" -o evidence.zip
cyberrange verify "$ARCHIVE"
cyberrange verify "$PACKAGE"
```

Do this before teardown even though teardown keeps the evidence: the copy is for people outside
the platform. Store the package digest separately from the package.

If the run's evidence store failed mid-run, the run is `invalid` and its package lists the
artifacts the store refused (`refused_by_store` in `package.json`; see
`docs/evidence-format.md`). Once the store is healthy again, put them back into the store.
This restores storage only: the run stays `invalid`, and the package and its digest do not
change. The route takes no package path, ID or digest, only a reason; it uses the package the
run recorded and refuses one that differs. It needs the range operator, tenant admin or
security approver role, is audited, and is safe to repeat:

```bash
curl -sS -X POST "$API/runs/$RUN_ID/evidence/recover" -H "$AUTH" -H "Idempotency-Key: recover-$RUN_ID" -H "Content-Type: application/json" -d '{"reason": "evidence store restored"}'
```

`recovered` names what was re-ingested and `already_present` what the store already held.
`409 recovery_conflict` means the store holds different bytes under a name: stop and raise it,
never overwrite. `409 recovery_package_mismatch` or `evidence_integrity_failed` means the
package on disk is not the one the run recorded or no longer verifies: treat it as tampering.
`409 run_state_invalid` means the run has not closed yet.

## 2. Preserve or sanitize

Apply the retention class and data handling the charter or event agreed. The platform keeps
artifacts under a retention hold and never disposes of one that is held; there is no API for
disposal yet, so sanitizing a package for release is a manual copy-and-redact step on the
exported copy, never on the stored original.

## 3. Reset or tear down

To reuse the range for another group, reset it to its checkpoint:

```bash
curl -sS -X POST "$API/ranges/$RANGE_ID/reset" -H "$AUTH"
```

To end the event, tear it down:

```bash
curl -sS -X POST "$API/ranges/$RANGE_ID/teardown" -H "$AUTH" -H "Content-Type: application/json" -d '{"reason": "event closeout"}'
curl -sS "$API/jobs/$JOB_ID" -H "$AUTH"
```

The job result is the lifecycle's own report: the final state (`archived` on success),
`reservation_released`, the reconciliation, anything already absent, empty evidence exports,
unverified steps and operator actions. Read all of it:

- `state: archived` and `reservation_released: true` and a clean reconciliation: done.
- `operator_actions` present, or the state still `teardown`: teardown stopped and kept the
  reservation held, because releasing addresses behind a live credential or path would be
  worse. Fix what the action names (a vCenter task, a credential), then call teardown again;
  it is safe to repeat and acts only on this reservation's resources.
- `empty_evidence_exports` lists collectors that had nothing to export: the evidence for that
  source is missing, say so in the report.

## 4. POC closeout

A POC range is released only through its closeout steps, in order. Each is recorded, and the
release is refused while any is open:

```bash
curl -sS "$API/poc/reservations/$RESERVATION_ID/closeout" -H "$AUTH"
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/revoke-vendor-access" -H "$AUTH"
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/evidence-retained" -H "$AUTH"
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/restore" -H "$AUTH" -H "Content-Type: application/json" -d '{}'
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/secrets-removed" -H "$AUTH" -H "Content-Type: application/json" -d '{"removed": ["secret://tenant-a/poc/vendor-api"]}'
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/licences-removed" -H "$AUTH" -H "Content-Type: application/json" -d '{"removed": ["shield-eval-licence"]}'
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/closeout/release" -H "$AUTH"
```

The `secrets-removed` and `licences-removed` bodies must list everything the charter agreed
(the example values are placeholders). `restore` needs the DUT restored to its baseline: reset
the range first (`POST /ranges/$RANGE_ID/reset`) so the restore receipts exist. `release` tears
the range down and answers a job. Site-to-site connectivity is withdrawn and its credentials
removed by the teardown (routes first); confirm in the job result and the reconciliation.

## 5. Reconcile

```bash
cyberrange reconcile
cyberrange health
```

Both must exit `0` with nothing orphaned. An orphan after a successful teardown is a defect to
raise, not to hide: plan §12 asks for no unresolved resource after a successful teardown.

## 6. Lessons learned

Record, in the event log: what ran, the validity of each run, any operator action taken, any
stop and why, defects found, and what to change in the template, the test case or these
runbooks. Manual.
