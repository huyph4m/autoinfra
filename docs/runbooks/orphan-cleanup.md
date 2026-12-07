# Orphan clean-up

Owner: platform SRE and virtualization administrators. Use when `cyberrange reconcile`,
`cyberrange health`, or the operations dashboard reports orphaned provider resources.

Safety invariant **3**: the platform **never** destroys resources outside a reservation's run
manifest and recorded receipts. Unmanaged VMs or networks on a shared vCenter are reported as
read-only drift or unmanaged inventory and are never touched automatically.

## 1. Generate the reconciliation report

Run a report-only reconciliation pass across every configured site and inspect the dashboard
orphan rollup:

```bash
cyberrange reconcile
curl -sS "$API/dashboard" -H "$AUTH"
```

`reconcile` never mutates provider state. Each finding is classified as:

- `orphans`: provider objects carrying a `reservation_id` tag that the control plane no longer
  holds in an active range or receipt.
- `missing`: resources recorded in an active range's receipts that no longer exist on the
  provider.

## 2. Check whether the reservation or range is still held

Look up the reservation named on the orphan finding:

```bash
curl -sS "$API/reservations/$RESERVATION_ID" -H "$AUTH"
```

- **Reservation is still `held` and has a range:** run range-scoped reconciliation and trigger
  normal teardown so the lifecycle removes its recorded resources in dependency order (NICs,
  workloads, port groups, VLAN/IP allocations):

  ```bash
  curl -sS -X POST "$API/ranges/$RANGE_ID/reconcile" -H "$AUTH"
  curl -sS -X POST "$API/ranges/$RANGE_ID/teardown" -H "$AUTH" -d '{}'
  ```

- **Reservation is `released` or unknown (true orphan):** the platform will refuse to delete the
  object automatically (invariant 3). Proceed to Step 3.

## 3. Manual removal under change control (released reservations only)

1. Confirm in the audit trail and instance list (`cyberrange instances list`) that no active or
   suspended instance references `$RESERVATION_ID`.
2. In vCenter (or the site provider console), locate **only** objects inside the designated range
   folder / distributed switch whose annotation or name prefix matches `cr-$RESERVATION_ID-*`.
   **Never** delete an object lacking a reservation tag or outside the configured range folder and
   resource pool.
3. Power off and delete the orphan VM(s) first, then delete the `cr-$RESERVATION_ID-*` distributed
   port group(s).
4. Record the change ticket, reservation ID, removed MOIDs, and operator identity in the shift log.

## 4. Re-verify clean reconciliation and health

```bash
cyberrange reconcile
cyberrange health
```

Both commands must exit `0` with `orphans: []` before reopening the site for new launches.
