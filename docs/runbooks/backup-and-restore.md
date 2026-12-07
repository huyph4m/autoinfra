# Backup and restore

Owner: platform SRE. Applies to durable deployments running `CYBERRANGE_STORAGE=sqlite` with
`CYBERRANGE_DATA_DIR` on an encrypted volume.

Safety invariants **5** (evidence is never erased), **8** & **13** (secret store values live
outside SQLite backups; only `secret://` references are stored in `connections.db`), and **12**
(IaC engine state directory is secret material and must remain `0700`/`0600` on an encrypted
volume).

## 1. Pre-backup health and configuration check

Confirm the deployment is healthy and check active storage paths and settings overrides before
taking a snapshot:

```bash
cyberrange health
cyberrange settings list
curl -sS "$API/health"
curl -sS "$API/settings/status" -H "$AUTH"
```

## 2. Online consistent backup

Use SQLite's online `.backup` API for every `*.db` file in `$CYBERRANGE_DATA_DIR` (never copy live
WAL-mode SQLite files with plain `cp` while the API is serving writes), then archive the database
snapshots together with Knowledge Center blobs, evidence packages, and the `0700` IaC state
directory:

```sh
umask 077
mkdir -p "$BACKUP_STAGE/db"
for db in "$CYBERRANGE_DATA_DIR"/*.db; do
  [ -e "$db" ] || continue
  sqlite3 "$db" ".backup '$BACKUP_STAGE/db/$(basename "$db")'"
done
tar -C "$CYBERRANGE_DATA_DIR" -czf "$BACKUP_STAGE/blobs-and-packages.tar.gz" \
  artifacts packages knowledge definitions 2>/dev/null || true
```

If `CYBERRANGE_IAC_STATE_DIR` is configured outside `CYBERRANGE_DATA_DIR`, archive it separately
with `umask 077` onto encrypted backup media (never store engine state in unencrypted object
storage).

## 3. Restore procedure

1. Stop the API and background worker processes so no writer holds locks on `CYBERRANGE_DATA_DIR`.
2. Move the damaged data directory aside for forensic retention (never overwrite evidence in
   place — invariant 5).
3. Recreate `$CYBERRANGE_DATA_DIR` (`chmod 0700`), restore each `*.db` file from
   `$BACKUP_STAGE/db/`, and extract `blobs-and-packages.tar.gz` (plus `CYBERRANGE_IAC_STATE_DIR` if
   applicable).
4. Ensure the operator secret store (`EnvSecretStore` or mounted `FileSecretStore`) provides every
   `secret://` reference and `secret_version` recorded in `connections.db`.

```sh
umask 077
mkdir -p "$RESTORE_DATA_DIR"
cp "$BACKUP_STAGE/db/"*.db "$RESTORE_DATA_DIR/"
```

## 4. Post-restore verification (before reopening traffic)

Before starting `cyberrange serve`, verify the audit hash chain, database integrity, and provider
reconciliation against the restored data directory:

```bash
cyberrange health
cyberrange reconcile
cyberrange scenarios list --tenant tenant-a
```

- `audit_chain` in `cyberrange health` **must** pass (`ok: true`). A broken audit chain means the
  backup archive is corrupt or tampered with; do not start the service.
- Review any `reconcile` drift caused by range changes that occurred after the backup point (follow
  [Orphan clean-up](orphan-cleanup.md)) before starting `cyberrange serve`.
