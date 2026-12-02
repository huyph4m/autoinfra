# Emergency response

Plan §12: stop stimuli, isolate sources, revoke access or routes, preserve evidence, assess the
boundary, communicate, and restore only under change control. Speed first for steps 1 to 3,
then preserve, then think.

Who may do what is enforced by policy: stopping a run needs a stop authority; revoking a grant
needs the access-revoke permission on the reservation. A refusal is audited. Do not look for a
workaround; ask someone who holds the role.

## 1. Stop the stimulus

Stop the run now. It is synchronous, it is never blocked by the reservation window, and it is
a no-op if the run already ended. It halts every running adapter and keeps their results; the
run then finishes its cleanup (evidence exported, the run's runner identity revoked). A stopped
run is never reported valid. An operator stop does not isolate the source segment: only the
automatic response to a traffic-path violation does that, so isolation after an operator stop
is steps 2 and 3.

```bash
curl -sS -X POST "$API/runs/$RUN_ID/stop" -H "$AUTH" -H "Content-Type: application/json" -d '{"reason": "suspected boundary violation"}'
```

Confirm:

```bash
curl -sS "$API/runs/$RUN_ID/timeline" -H "$AUTH"
```

The stop record names who stopped it and why. The run ends `closed` with end condition
`stopped`.

## 2. Revoke access

Revoke each user VPN grant of the reservation. Sessions end first, then the credentials are
revoked:

```bash
curl -sS "$API/reservations/$RESERVATION_ID/access-grants" -H "$AUTH"
curl -sS -X DELETE "$API/access-grants/$GRANT_ID" -H "$AUTH"
```

A site-to-site POC tunnel is withdrawn by the POC owner or a named stop authority of its route
matrix: routes are withdrawn before credentials are revoked, and if withdrawal fails the
firewall stays in place and the teardown record says so.

**Emergency disconnect.** Faster than one grant at a time: one call ends every session, revokes
every grant of the reservation and quarantines it (no new grant or login until the quarantine is
lifted). It needs the access-revoke permission on the reservation (stop authorities, and the
trainer who owns it), it works on an expired or cancelled reservation too, and it touches
nothing but access: addresses are not released, the range is not torn down, evidence and the
audit trail are untouched. Repeating it is a no-op, so run it again if you are unsure it landed.

```bash
curl -sS -X POST "$API/reservations/$RESERVATION_ID/emergency-disconnect" -H "$AUTH" -H "Content-Type: application/json" -d '{"reason": "suspected boundary violation"}'
```

The answer lists the grants revoked and sessions ended and the quarantine record (who, when, why).
If it is `502 credential_revocation_failed`, access is already cut and quarantined but a
credential could not be revoked: repeat the call until it succeeds. To cut the grants but not
quarantine (rare), send `"quarantine": false`. Check the state at any time:

```bash
curl -sS "$API/reservations/$RESERVATION_ID/quarantine" -H "$AUTH"
```

A quarantine is lifted only in step 7, under change control; until then the reservation takes
no new grants. If the quarantine is not enough, cancel the reservation:

```bash
curl -sS -X POST "$API/reservations/$RESERVATION_ID/cancel" -H "$AUTH"
```

## 3. Isolate

Quarantining the reservation's access is step 2's emergency disconnect. If the concern is
a path that should not exist, cut access (step 2), and do not provision, reset or extend
anything on the range until step 5. For a POC, revoke the vendor's access (step 2 of the closeout
runbook, `revoke-vendor-access`) and revoke the product baseline so no further negative stimulus
can start:

```bash
curl -sS -X POST "$API/poc/reservations/$RESERVATION_ID/baseline/revoke" -H "$AUTH" -H "Content-Type: application/json" -d '{"reason": "boundary concern"}'
```

## 4. Preserve evidence

Nothing about stopping or tearing down erases evidence, but copy it out before anyone touches
the range. Export the package and verify the copy:

```bash
curl -sS "$API/runs/$RUN_ID/evidence" -H "$AUTH"
curl -sS "$API/runs/$RUN_ID/evidence/export" -H "$AUTH" -o evidence.zip
cyberrange verify "$ARCHIVE"
```

`verify` exits `0` only if every artifact matches its recorded hash and the manifest digest is
intact. Record the package digest from the `evidence` response somewhere other than the system
that produced it (a ticket): that is what makes a later forgery detectable.

Preserve the audit trail too. Query the events for the reservation and run:

```bash
curl -sS "$API/audit?subject_id=$RUN_ID" -H "$AUTH"
cyberrange health
```

`health` verifies the audit chain; a failure there is part of the incident.

## 5. Assess the boundary

- Read the run timeline and its monitor events: which monitor fired (path, target health,
  telemetry loss, clock drift, configuration drift) and when.
- Reconcile the range: any resource the plan did not create is a finding.

  ```bash
  curl -sS -X POST "$API/ranges/$RANGE_ID/reconcile" -H "$AUTH"
  cyberrange reconcile
  ```

- For a site-to-site POC, read the tunnel's teardown record and confirm no route or key
  remains. The remaining paths are listed explicitly; an empty list is the only good answer.

## 6. Communicate

Tell, in this order: the event lead, the security contact, the tenant owner, and for a POC the
sponsor and the partner network team. Say what was stopped, what was revoked, what was kept,
and what you do not yet know. Manual; nothing in the platform sends notifications.

## 7. Restore only under change control

Do not reset, re-provision or re-run until someone with change authority has signed off on the
cause. Then lift the quarantine, if there is one. Lifting is a separate permission
(`access.quarantine.lift`), held by the tenant admin and the security approver only. The trainer
who owns the lab and the operator who stopped it cannot lift it, so the party that was contained
(or triggered the stop) never undoes it alone. It needs a reason, is audited, and is a no-op on a
reservation that is not quarantined. It restores no grant: every user requests access again.

```bash
curl -sS -X POST "$API/reservations/$RESERVATION_ID/quarantine/lift" -H "$AUTH" -H "Content-Type: application/json" -d '{"reason": "cause fixed, change CHG-123 signed off"}'
```

Then:

```bash
curl -sS -X POST "$API/ranges/$RANGE_ID/reset" -H "$AUTH"
```

reverts the range to its recorded checkpoint, and then the daily health check, pre-event
readiness and a fresh run apply as for any event. If the range cannot be trusted, tear it down
(closeout runbook) and rebuild.
