# Backup, restore and approver recovery

## What to back up

Everything stateful lives in three locations (volumes in the compose deployment). Back up all
of them together; a partial restore breaks references between them.

1. **Data directory** (`CYBERRANGE_DATA_DIR`): all `*.db` SQLite files (scenarios, revisions,
   node definitions, users, sessions, audit trail, settings), `artifacts/`,
   `definition-blobs/`, `packages/`.
2. **Knowledge blob directory** (`CYBERRANGE_KNOWLEDGE_DIR`, default `knowledge/` under the
   data directory): content-addressed uploads.
3. **IaC engine state** (`iac-state/` under the data directory): secret material
   (invariant 12). Store the archive like a secret.

## Procedure

```bash
docker compose -f deploy/compose.yml stop           # a consistent, quiescent copy
deploy/backup.sh backup /backups/cyberrange-$(date +%F).tar
docker compose -f deploy/compose.yml start
```

Restore into a **fresh installation** (new, empty volumes), then start:

```bash
docker compose -f deploy/compose.yml create        # creates empty volumes
deploy/backup.sh restore /backups/cyberrange-2026-01-01.tar
docker compose -f deploy/compose.yml up -d
```

After the restart the audit hash chain, scenarios, node definitions, users and Knowledge
Center entries (with their asset bytes) are as they were. The restore test
(`tests/deploy/test_backup_restore.py`) proves this round trip on a SQLite deployment. The restored
audit chain verifies through `SqliteAuditStore.verify_chain()` (the same check the test runs).

Environment values (including `CR_SECRET_*` secrets) are **not** in a backup: keep them in your
secret manager and supply them at start.

## Approver recovery

Administration cannot escalate (invariant 15). A platform administrator, or a tenant
administrator holding `user.manage`, **cannot reset credentials, disable or edit a user who
holds approver permissions** (for example `security_approver`), and the API never mints an
approver-grade role. If the only approver is locked out or lost:

1. Invite a replacement user (**Administration, Users, Invite**) and let them accept.
2. Add a decision D17 entry for that user to `CYBERRANGE_BOOTSTRAP_ASSIGNMENTS`
   (`login:role:tenant`, comma-separated), for example
   `new.approver:security_approver:acme`.
3. Restart. Assignments are applied idempotently at start-up and audited with a system actor.
4. Remove the lost approver's assignment through the API as usual (the replacement now holds
   the role) and, if desired, keep or remove the environment entry.

An unknown user, role or tenant in `CYBERRANGE_BOOTSTRAP_ASSIGNMENTS` stops start-up with a
clear error and starts nothing.
