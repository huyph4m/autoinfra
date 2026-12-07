# Credential rotation

Owner: platform and tenant administrators (`connection.manage`). Use for scheduled secret rotation
or emergency credential replacement on saved external connections (vCenter, IaC hosts, VPN
gateways).

Safety invariants **8** and **13**: connections store only opaque `secret://` references, never
secret values. Credentials are write-only in the operator secret store (`EnvSecretStore` or
mounted `FileSecretStore`) and are never accepted, echoed, logged, or returned by the CLI or API.

## 1. List connections and identify the current `secret_version`

```bash
cyberrange connections list
curl -sS "$API/connections" -H "$AUTH"
```

Note the connection's `id` (`con_...`), `credential_ref` (for example
`secret://tenants/acme/vcenter`), and current `secret_version` (`n`, starting at `1`).

## 2. Provision version `n + 1` in the secret store before rotating

Keep version `n` in place so any in-flight provisioning or teardown job that started with version
`n` finishes cleanly without authentication errors:

- **Mounted file secret store (`FileSecretStore`):** write the new secret value to
  `CR_SECRET_<REF>_V<n+1>_PASSWORD` (mode `0600`, owned by the service account) alongside the
  existing version `n` file.
- **Environment secret store (`EnvSecretStore`):** set `CR_SECRET_<REF>_V<n+1>_PASSWORD` in the
  service unit's secret environment file and reload the worker environment.

Verify that the new credential works on the target system before advancing the connection.

## 3. Advance the connection to version `n + 1` and probe health

Trigger rotation (which verifies that version `n + 1` resolves in the secret store before
committing the bump; if `V<n+1>` is missing, rotation fails closed with `secret_unresolved` and
keeps version `n`):

```bash
curl -sS -X POST "$API/connections/$CONNECTION_ID/rotate" -H "$AUTH"
curl -sS -X POST "$API/connections/$CONNECTION_ID/test" -H "$AUTH"
curl -sS -X POST "$API/integrations/$CONNECTION_ID/check" -H "$AUTH"
curl -sS "$API/integrations/$CONNECTION_ID" -H "$AUTH"
```

Or run the rotation and health probe from the operator CLI:

```sh
cyberrange connections rotate "$CONNECTION_ID"
cyberrange connections test "$CONNECTION_ID"
```

Confirm `secret_version` incremented by `1`, `status` is `healthy`, and an audit event
`connection.rotate` was recorded.

## 4. Retire version `n` after in-flight jobs drain

Once `cyberrange instances list` shows no in-flight workflow launched prior to the rotation
timestamp, remove the old version `n` secret file or variable from the secret store.
