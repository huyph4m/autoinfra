# Recovering from a bad stored setting

Owner: platform administrators (`settings.manage`) and host operators with service-account access
to `CYBERRANGE_DATA_DIR`. Use when start-up or `cyberrange health` fails closed with
`stored_setting_invalid`, or when a value saved in the Settings area (`settings.db`) unexpectedly
overrides an environment variable under decision D19 precedence (`Default` -> `Environment or
launcher` -> `Settings`).

Safety invariants **1**, **8**, and **13**: candidate and stored settings are validated against the
full `Settings` schema. When a stored record in `settings.db` is corrupt or no longer passes
start-up validation, the platform refuses to start, reports `stored_setting_invalid` naming only
`details.key`, and **never** echoes or logs the raw stored value.

## 1. Identify the stored setting key

If the API or CLI can still open the configuration catalog (for example, to inspect stored
overrides before a restart):

```bash
cyberrange settings list --source settings
cyberrange settings get job_workers
curl -sS "$API/settings/status" -H "$AUTH"
```

If `settings.db` contains a record that fails validation at start-up, both `cyberrange serve` and
`cyberrange health` stop immediately and emit a structured JSON error on stdout/logs with
`"code": "stored_setting_invalid"` and `"details": {"key": "<setting_key>"}`. Record that key.

## 2. Remove the bad stored setting offline

Run `cyberrange settings unset` as the service account that owns `CYBERRANGE_DATA_DIR`. The
`unset` subcommand operates directly on `settings.db` without booting the API services, removes
the stored entry, appends a `settings.reset` event to `audit.db` (on SQLite deployments), and
restores the environment variable or catalog default:

```bash
cyberrange settings unset job_workers
```

When targeting a specific SQLite data directory explicitly while the server is stopped:

```sh
cyberrange settings unset "$SETTING_KEY" --data-dir "$DATA_DIR"
```

Repeat `unset` if a second stored key was also invalid and is named on the next check.

## 3. Verify health and restart the service

Confirm that `cyberrange health` passes (including `audit_chain` and `settings_overrides`) and
that effective settings resolve cleanly from the environment and catalog defaults:

```bash
cyberrange health
cyberrange settings list
```

Restart the API (`cyberrange serve`) and verify `/settings` and `/settings/status`:

```bash
curl -sS "$API/settings" -H "$AUTH"
curl -sS "$API/settings/status" -H "$AUTH"
```
