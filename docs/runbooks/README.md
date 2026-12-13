# Runbooks

Operational procedures for plan §12 ("Standard Runbooks"), written against the commands that
exist today: the `cyberrange` CLI and the REST API under `/api/v1` (`docs/openapi.json`).

| Runbook | When |
|---|---|
| [Daily health check](daily-health-check.md) | Start of every service day |
| [Stuck instance](stuck-instance.md) | An instance is wedged in provisioning, resetting, or teardown |
| [Orphan clean-up](orphan-cleanup.md) | `cyberrange reconcile` or `health` reports provider drift |
| [Credential rotation](credential-rotation.md) | Routine or emergency secret rotation for a saved connection |
| [Recovering from a bad stored setting](bad-stored-setting.md) | Start-up or `health` fails with `stored_setting_invalid`, or a stored setting must be cleared offline |
| [vCenter read-only monitoring](vcenter-monitoring.md) | Registering a vCenter virtualization platform with a least-privilege read-only account |
| [Backup and restore](backup-and-restore.md) | Scheduled SQLite/artifact/state backup and disaster recovery |
| [IaC runner](iac.md) | Operating simulated and opt-in live OpenTofu/Ansible/Compose engines |
| [vCenter integration](vcenter.md) | Operating vCenter sites and opt-in live vCenter verification |
| [VPN access gateway](vpn.md) | Operating the WireGuard access gateway |
| [Pre-event readiness](pre-event-readiness.md) | Before a training event or POC session |
| [Emergency response](emergency-response.md) | A boundary, safety or evidence concern during an event |
| [Closeout](closeout.md) | End of an event or POC |
| [Live vCenter smoke test](live-vcenter-smoke.md) | Opt-in check of a real vCenter site; not routine |

## Conventions

- `cyberrange` is the operator CLI (`python -m cyberrange.cli` if it is not installed). Every
  command prints one JSON document on stdout and a short line on stderr. Exit codes: `0` ok,
  `1` a problem was found or the platform refused, `2` bad usage or an input that does not exist
  or cannot be read. One rule: input that can be read but is malformed (a bad topology, a
  directory that is not an evidence package) is a problem found, so exit `1`.
- `cyberrange health` and `cyberrange reconcile` look at the deployment the API serves, by reading
  the same environment: `CYBERRANGE_STORAGE=sqlite`, `CYBERRANGE_DATA_DIR`,
  `CYBERRANGE_INVENTORY_FILE` and, for a real vCenter site, `CYBERRANGE_ESXI_REAL_SITES`. Run them
  as the service account that owns the data directory. With the default in-memory storage they
  see an empty deployment: `health` then warns on its `storage` check, because every other check
  is vacuous, and `reconcile` is trivially clean.
- The API is started with the CLI, which runs `uvicorn "cyberrange.api:create_app" --factory`
  and reads the same `CYBERRANGE_*` settings. It listens on loopback unless told otherwise, and
  refuses every request until an identity provider is configured:

  ```bash
  cyberrange serve --host 127.0.0.1 --port 8000
  ```

- API calls are shown with `curl`. `$API` is the base URL including `/api/v1`, and `$AUTH`
  stands for whatever your identity provider needs (an `Authorization` header). The API refuses
  every request without an identity, and every state-changing call is audited. Long operations
  (provision, reset, teardown, run start) answer `202` with a job; poll `GET /jobs/$JOB_ID`.
- Variables in snippets (`$RANGE_ID`, `$RUN_ID`, `$RESERVATION_ID`, `$GRANT_ID`, ...) are IDs from
  the API. Replace them; do not guess them.
- Nothing in these runbooks deletes provider resources by hand. Removal is teardown's job, and
  teardown acts only on what is recorded for its own reservation. If a runbook says "operator
  action", it names what to do in vCenter yourself, and only for objects named for that
  reservation.

## These snippets are tested

`tests/e2e/test_runbooks.py` extracts every fenced `bash` block in this directory. Each
`cyberrange ...` command is run in-process, in dry-run conditions (a fixed simulation clock for
`scenario run` and `compile`, a fresh empty deployment for `health` and `reconcile`, `uvicorn.run`
replaced for `serve`), and must exit as the snippet says. Each `curl` snippet must name a method
and path that exist in `docs/openapi.json`. A runbook cannot drift from the commands without the
suite failing. Commands that need a deployment you do not have in the test (`$PACKAGE` from a
real event, say) are given a stand-in file of the right kind. The test proves the commands are
well formed and the routes real; it does not prove the procedure is right for your site.

A line that ends with `# expect-exit: 1` is shown with the exit code it produces on purpose
(for example a verification of a package that was tampered with).
