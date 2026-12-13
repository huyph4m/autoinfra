# Deployment and container operations

The platform ships as one container image (`deploy/Dockerfile`) and a compose file
(`deploy/compose.yml`). Every setting is listed, with its default, apply class and whether it
takes a `secret://` reference, in [configuration.md](configuration.md) (generated from the
settings catalog).

## Build and start

```bash
cp deploy/.env.example deploy/.env       # set CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD
docker compose -f deploy/compose.yml --env-file deploy/.env up --build
```

Open <http://127.0.0.1:8000/>. The port is bound to loopback; put a TLS-terminating reverse
proxy in front before exposing it.

### First sign-in and the bootstrap administrator

Identity is always a session: every request except sign-in and health is `401` until someone
signs in (`CYBERRANGE_IDENTITY` is retired; any value other than `none` stops start-up).

1. On a fresh data volume the platform creates one platform administrator from
   `CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN`, `_TENANT` and `_PASSWORD_REF`. The reference
   `secret://bootstrap/admin` is resolved from `CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD`.
2. Sign in at `/` with that login and password (API: `POST /api/v1/auth/sign-in`).
3. Invite further users and assign roles from **Administration**. Change platform
   configuration in **Settings** (see precedence in the configuration reference).

The administrator is created once. Later starts change nothing, so changing the environment
password afterwards does not reset it.

## Container hardening

| Control | Where |
|---|---|
| Non-root user, UID/GID `10001` | `USER` in the Dockerfile, `user:` in compose |
| Read-only root filesystem | `read_only: true`; only `/tmp` (tmpfs) and the volumes below are writable |
| No capabilities, no privilege gain | `cap_drop: [ALL]`, `no-new-privileges:true` |
| No secrets in the image or compose file | the password comes from `deploy/.env`, required at start (`:?`) |

Declared volumes (the only persistent, writable state):

| Volume | Mount | Holds |
|---|---|---|
| `cyberrange-data` | `/var/lib/cyberrange` | SQLite databases (including the audit trail), evidence artifacts, definition blobs |
| `cyberrange-knowledge` | `/var/lib/cyberrange-knowledge` | Knowledge Center blob store |
| `cyberrange-iac-state` | `/var/lib/cyberrange/iac-state` | IaC engine state (secret material, invariant 12) |

## Fail-fast start-up

`deploy/entrypoint.py` validates the configuration **before** creating anything. A missing
or invalid setting prints one line and exits with status `78`; no database, directory or
partial state is created. It refuses: invalid values (bounds, CIDR, endpoint), `sqlite` without
`CYBERRANGE_DATA_DIR`, the retired `CYBERRANGE_IDENTITY`, an unwritable data or knowledge
directory, a missing inventory file, and, on a fresh volume, a missing bootstrap administrator
or an unresolvable `CR_SECRET_<REF>_PASSWORD`.

## Health

`GET /api/v1/health` needs no sign-in. The image has a `HEALTHCHECK` on it.

## Opt-in container tests

```bash
CYBERRANGE_RUN_CONTAINER_TESTS=1 pytest -m container tests/deploy
```

They build the image, start it with documented settings only, wait for readiness and sign in.
They are skipped when no container runtime (`docker` or `podman`) or the variable is absent.

## Knowledge Center downloads

Asset downloads verify the blob checksum once and remember the verified file identity (size,
modification and change time, inode) in memory, so HTTP range requests on large videos do not
re-hash the file; any change to the blob is re-verified in full and refused if it no longer
matches. Each user is limited to 600 download requests per 60 seconds; beyond that the request
fails closed with `download_rate_limited` and a `retry_after_seconds` hint.
