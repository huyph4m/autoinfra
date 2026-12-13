# autoinfra — Cyber Range Platform

A vendor-neutral cyber range platform. You compose a network topology (or start from an
approved template), reserve capacity, provision an isolated range on **VMware vCenter with
distributed switches**, choose a test case, and run an explainable stimulus plan (TRex,
Ostinato, Atomic Red Team, MITRE Caldera). Every run produces a hash-verified evidence package
and a scorecard, and the range is torn down cleanly afterwards.

> **What is real and what is simulated.** Only the vCenter provider talks to real
> infrastructure, and only for a site you explicitly opt in. The traffic generators, the
> adversary-emulation tools, the VPN gateway and the lab devices sit behind adapters with
> **simulated** backends: the platform plans, records and audits their work but sends no
> real traffic and runs no real tools. See [`docs/acceptance.md`](docs/acceptance.md) for
> exactly what is demonstrated and what still needs real infrastructure.

- [1. Install](#1-install)
- [2. Configure](#2-configure)
  - [Settings reference](#settings-reference)
  - [Identity (who can call the platform)](#identity-who-can-call-the-platform)
  - [Provider: vCenter + distributed switches](#provider-vcenter--distributed-switches)
  - [Provider credentials](#provider-credentials)
  - [VPN user access](#vpn-user-access)
  - [Site-to-site access (POCs)](#site-to-site-access-pocs)
  - [Traffic and emulation integrations](#traffic-and-emulation-integrations)
  - [Quotas and approvals](#quotas-and-approvals)
- [3. Run and access the platform](#3-run-and-access-the-platform)
- [4. Features and URIs](#4-features-and-uris)
- [5. Typical workflow](#5-typical-workflow)
- [6. Operations](#6-operations)
- [7. Further reading](#7-further-reading)

---

## 1. Install

**Prerequisites:** Python 3.12 or newer and git. Node.js 20+ is needed only to build the web
designer. The `pyvmomi` extra is needed only to connect to a real vCenter.

```bash
git clone https://github.com/huyph4m/autoinfra.git
```

```bash
cd autoinfra && git checkout claude/cyber-range-mvp
```

```bash
python -m venv .venv && source .venv/bin/activate
```

Install the platform with its development tools:

```bash
pip install -e ".[dev]"
```

Add the vCenter client if you will connect to a real vCenter:

```bash
pip install -e ".[dev,esxi]"
```

Build the web designer once (the output goes to `src/cyberrange/web/static/`, which is not
committed):

```bash
cd frontend && npm ci && npm run build && cd ..
```

Check the installation. Use `python -m pytest`, not bare `pytest`:

```bash
python -m pytest && ruff check . && ruff format --check .
```

Try a complete simulated scenario without starting a server. It provisions a range, runs a
test case, writes an evidence package to `./out`, verifies it and tears everything down:

```bash
cyberrange scenario run --out ./out
```

---

## 2. Configure

The platform is configured by `Settings` (`src/cyberrange/api/settings.py`). Every setting
fails closed: an unknown or inconsistent value stops the platform from starting.

There are two ways to set it:

- **Environment variables**, read by `cyberrange serve`, `cyberrange health` and
  `cyberrange reconcile`. They cover storage, the bootstrap administrator, the inventory and
  real-vCenter opt-in.
- **The Settings area** of the web application (Revision 3) for the items marked editable; a
  stored value wins over the environment (default, then environment or launcher, then Settings).
- **A small launcher script** for everything else (VPN gateway, quotas). See
  [Run with a launcher](#run-with-a-launcher-full-configuration).

The complete, generated list of settings (default, environment variable, apply class, whether it
takes a `secret://` reference) is in
[`docs/operations/configuration.md`](docs/operations/configuration.md). Container deployment,
backup/restore and approver recovery are in [`docs/operations/`](docs/operations/deployment.md).

### Settings reference

Every setting is listed in [`docs/operations/configuration.md`](docs/operations/configuration.md),
generated from the platform settings catalog (`cyberrange.platform_settings.SETTINGS_CATALOG`)
so it cannot drift from the code. The settings you need first:

| Setting | Environment variable | Default | Meaning |
|---|---|---|---|
| `storage` | `CYBERRANGE_STORAGE` | `memory` | `memory` loses everything on exit. Use `sqlite` for anything but a quick try. |
| `data_dir` | `CYBERRANGE_DATA_DIR` | temporary | Directory for the sqlite files, evidence and exported packages. Required with `sqlite`. |
| `bootstrap_admin` | `CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN`, `_TENANT`, `_PASSWORD_REF`, `_DISPLAY_NAME` | none | The first platform administrator, created once. Without it nobody can sign in. |
| `bootstrap_assignments` | `CYBERRANGE_BOOTSTRAP_ASSIGNMENTS` | none | Initial role assignments `login:role:tenant`, including approver roles the API never grants. |
| `inventory_file` | `CYBERRANGE_INVENTORY_FILE` | shipped mock site | Inventory YAML describing your sites. |
| `esxi_sites` | `CYBERRANGE_ESXI_REAL_SITES` | none | Sites that use the real vCenter client. |

`CYBERRANGE_IDENTITY` is retired: identity is always a session, and any value other than `none`
stops start-up.

### Identity (who can call the platform)

Every request except sign-in and health needs a signed-in user with a **tenant** and one or
more **roles**. Out of the box nobody exists, so every request is `401` until the **bootstrap
administrator** is configured and signs in.

1. Configure the first platform administrator with environment variables. The password is never
   configured directly: the reference is resolved from `CR_SECRET_<REF>_PASSWORD`
   (`secret://bootstrap/admin` becomes `CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD`).
   ```bash
   export CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN=admin CYBERRANGE_BOOTSTRAP_ADMIN_TENANT=acme
   export CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF=secret://bootstrap/admin
   export CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD='choose-a-strong-passphrase-1A'
   ```
2. Start the platform. The administrator is created once; later starts change nothing.
3. Open `/` and sign in, or call `POST /api/v1/auth/sign-in` (`{"login", "password",
   "delivery": "cookie" | "bearer"}`). Browsers get a session cookie plus CSRF token; scripts
   use `"delivery": "bearer"` and send `Authorization: Bearer <token>`.
4. Invite further users from **Administration**; they accept the invitation and set a password.
   Approver-grade roles are never granted through the API: seed the first holders with
   `CYBERRANGE_BOOTSTRAP_ASSIGNMENTS` (see
   [approver recovery](docs/operations/backup-restore.md#approver-recovery)).

For single sign-on, implement the `IdentityProvider` protocol in
`src/cyberrange/api/identity.py` (`name`, `production_ready = True`,
`authenticate(request) -> Principal`, `openapi_security()`) and pass it to
`create_app(identity_provider=...)` in a launcher. The header identity used by the test suites
is not selectable by any setting.

**Roles:**

| Role | Can do |
|---|---|
| `trainee` | Use the labs they are granted; request their own VPN grant |
| `trainer` | Author topologies, reserve, provision, request and stop runs in their own reservations |
| `evaluator` | Like a trainer for evaluations; POC attestations when named in a charter |
| `range_operator` | Operate ranges: approve reservations, reset, teardown, stop any run, recover evidence, emergency disconnect |
| `tenant_admin` | Administer the tenant: approve and extend reservations, operate ranges, lift a quarantine |
| `security_approver` | Approve runs, charters and vendor access; stop runs; lift a quarantine |
| `network_approver` | Approve runs and charters; stop runs |
| `auditor` | Read-only audit and evidence |
| `template_owner` | Own the approved template catalog |
| `test_owner` | Own the test-case catalog |
| `vendor_operator` | Just-in-time vendor access to a POC device, never anything else |

The exact rules are in the policy bundle, `src/cyberrange/policy/default_bundle.yaml`, and
the live version and hash are served at `GET /api/v1/policy`.

### Provider: vCenter + distributed switches

Sites are described in an inventory YAML. Two samples ship with the code:

- `src/cyberrange/inventory/samples/mock-site.yaml`: a simulated site, the default.
- `src/cyberrange/inventory/samples/esxi-single-site.yaml`: a vCenter site.

A vCenter site looks like this (abridged; copy the sample for the full set of fields):

```yaml
schema_version: 1
sites:
  - name: lab-east
    provider: esxi
    isolation_tier: 3
    adapter_families: [compute, network, physical_lab, access, traffic_attack, telemetry]
    adapters: [trex, ostinato, atomic-red-team, caldera, wireguard, openvpn]
    esxi:
      vcenter:
        endpoint: vcenter-east.lab.example.internal
        credentials: {ref: "secret://sites/lab-east/vcenter-service-account"}
        verify_tls: true
      datacenter: dc-east
      clusters: [{name: range-cluster-a, vcpu: 256, memory_mb: 1048576}]
      datastores: [{name: ds-range-01, free_gb: 8000, clusters: [range-cluster-a]}]
      template_locations: [{name: approved, folder: /dc-east/vm/templates/approved}]
      range_folder: /dc-east/vm/cyber-range
      range_resource_pool: /dc-east/host/range-cluster-a/Resources/cyber-range
      distributed_switch:
        name: vds-range
        mirroring_sessions_allowed: true
        range_vlans: [{first: 2000, last: 2999}]
```

How the platform uses vCenter:

- Each range segment becomes its own **distributed port group** on the named switch. The
  switch itself is never modified.
- VMs are cloned only from templates in the approved template folders, into `range_folder`
  and `range_resource_pool`, and tagged with their reservation.
- Teardown removes only what was recorded for that reservation.
- Approved templates must exist in vCenter as `name:version`, plus an `evidence-collector`
  template used for each topology's collector VM.

Point the platform at your inventory:

```bash
export CYBERRANGE_INVENTORY_FILE=/etc/cyberrange/inventory.yaml
```

**Until you opt a site in, it uses a built-in fake vCenter**, so you can try a vCenter
inventory safely. To use the real vCenter for a site, opt it in by name:

```bash
export CYBERRANGE_ESXI_REAL_SITES=lab-east
```

The platform then connects to that vCenter at startup and refuses to start, with a stable
error code, if anything is wrong: the site is not `provider: esxi` (`not_an_esxi_site`), it
is not in the inventory (`unknown_esxi_site`), the credential is not a `secret://` reference
(`invalid_credential_reference`), the credentials cannot be resolved
(`credential_unresolved`), the distributed switch is missing (`vds_not_found`), or vCenter
does not answer within 30 seconds (`vcenter_connect_timeout`).

The minimal vCenter privileges for the service account are listed in
[`docs/providers/esxi.md`](docs/providers/esxi.md#minimal-vcenter-service-account-privileges-amendment-a1).

### Provider credentials

Credentials never appear in the inventory, settings, logs or API responses. The inventory
holds only a **secret reference**; the value is read from environment variables at connect
time. The variable names are derived from the reference: upper-cased, every run of
non-alphanumeric characters replaced by `_`, prefixed with `CR_SECRET_`, with `_USERNAME` and
`_PASSWORD` suffixes.

For `secret://sites/lab-east/vcenter-service-account`:

```bash
export CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_USERNAME=svc-cyberrange
```

Enter the password without echoing it or saving it to shell history:

```bash
read -rs CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD && export CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD
```

To print the exact variable names for a reference:

```bash
python -c "from cyberrange.providers.esxi import env_var_names; print(env_var_names('secret://sites/lab-east/vcenter-service-account'))"
```

In production, inject these variables from your secret manager into the service's
environment rather than exporting them by hand.

**Before the first real use**, run the opt-in smoke test against a test site. It provisions
and fully removes one small template and lists anything it could not remove:
[`docs/runbooks/live-vcenter-smoke.md`](docs/runbooks/live-vcenter-smoke.md).

### VPN user access

Trainees and trainers reach their lab through a per-user VPN grant, WireGuard or OpenVPN.

- A grant allows **only the routes of that user's lab**: never a default route, never the
  management network. Each client is pinned to one source address, and a bandwidth limit is
  recorded per grant.
- Grants expire with the reservation and are revoked before its addresses are released.
- The client config contains a `secret://` reference where the private key belongs; your key
  delivery service substitutes the key at the last hop.

Configure the gateway in a launcher (these are not environment variables):

```python
Settings(
    access_client_pool="10.99.0.0/24",
    access_gateway_endpoint="vpn.example.internal:51820",
    access_gateway_public_key="<your gateway's public key>",
)
```

> The VPN backend in this build **renders and records** client and gateway configuration; it
> does not configure a real gateway. Applying the rendered gateway peer stanzas to your
> WireGuard or OpenVPN server, and enforcing bandwidth and source-address rules there, is
> still to be verified on real gateways.

Who receives grants is recorded when the reservation is created (`access_grants` in the
reservation request: trainees, trainers and evaluators, each limited to nodes a user can
reach). The reservation owner can always request their own grant.

### Site-to-site access (POCs)

For a proof of concept with a remote site, the platform creates a per-POC tenant VRF, key
material, a peer and a default-deny firewall built from the charter's approved **route
matrix**. Overlapping address space is refused unless a NAT rule covers it, and unusable
tunnel MTUs are refused. If the remote can reach anything outside the approved prefixes, the
routes are withdrawn and the tunnel is suspended. Teardown always runs in this order: withdraw
routes, revoke credentials, remove keys, remove firewall rules, verify no path remains.

Site-to-site tunnels are planned from the topology and the approved POC charter; there is no
separate configuration file. Like the VPN, the tunnel backend is simulated in this build.

### Traffic and emulation integrations

The site's `adapters` list in the inventory names the integrations available there:

| Adapter | Purpose |
|---|---|
| `trex`, `ostinato` | Traffic generation (throughput, mixes, replays) |
| `atomic-red-team` | Endpoint technique emulation, only on range-owned endpoints |
| `caldera` | Adversary emulation, only on range-owned endpoints |
| `wireguard`, `openvpn` | User VPN access |

All of them are simulated: a run records technique IDs, profile names and counters, never
payloads or exploit code. Generator ports and licences are declared per site
(`generator_ports`, `licenses`) and reserved like any other capacity.

### Quotas and approvals

- **Quotas.** By default each role has concurrent-usage limits from the policy bundle (for
  example a `trainer` may hold 64 vCPU and 40 access grants). To set limits per tenant
  instead, pass `tenant_quotas` in a launcher, for example
  `{"acme": {"vcpu": 128, "memory_mb": 524288, "storage_gb": 4000, "access_grants": 40}}`.
  A tenant without a limit is denied.
- **Approvals.** Reservations need approval by a `range_operator` or `tenant_admin`. Runs
  need approval of their exact manifest hash. POC charters need security and network
  approvers who are not the author.

---

## 3. Run and access the platform

### Quick start (local evaluation)

```bash
export CYBERRANGE_STORAGE=sqlite CYBERRANGE_DATA_DIR=./data
export CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN=admin CYBERRANGE_BOOTSTRAP_ADMIN_TENANT=acme
export CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF=secret://bootstrap/admin
export CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD='choose-a-strong-passphrase-1A'
```

```bash
cyberrange serve --host 127.0.0.1 --port 8000
```

Then open:

| What | URL |
|---|---|
| Web application (sign in here) | http://127.0.0.1:8000/ |
| Interactive API docs | http://127.0.0.1:8000/api/docs |
| OpenAPI document | http://127.0.0.1:8000/api/openapi.json (also committed as [`docs/openapi.json`](docs/openapi.json)) |
| Health check (no sign-in) | http://127.0.0.1:8000/api/v1/health |

Call the API with curl by signing in first:

```bash
TOKEN=$(curl -s http://127.0.0.1:8000/api/v1/auth/sign-in -H 'Content-Type: application/json' \
  -d '{"login":"admin","password":"choose-a-strong-passphrase-1A","delivery":"bearer"}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -s http://127.0.0.1:8000/api/v1/catalog/templates -H "Authorization: Bearer $TOKEN"
```

`cyberrange serve` listens on loopback unless told otherwise. To expose it, put it behind a
TLS-terminating reverse proxy. To run it as a hardened container, see
[`docs/operations/deployment.md`](docs/operations/deployment.md).

### Run with a launcher (full configuration)

Use a launcher when you need settings that have no environment variable, or a single
sign-on identity provider:

```python
# serve.py
import uvicorn

from cyberrange.api import create_app
from cyberrange.api.settings import EsxiSiteSettings, Settings


def app():
    settings = Settings(
        storage="sqlite",
        data_dir="/var/lib/cyberrange",
        inventory_file="/etc/cyberrange/inventory.yaml",
        esxi_sites={"lab-east": EsxiSiteSettings(client="pyvmomi", allow_real_vcenter=True)},
        access_gateway_endpoint="vpn.example.internal:51820",
        access_gateway_public_key="<gateway public key>",
        tenant_quotas={"acme": {"vcpu": 128, "memory_mb": 524288, "access_grants": 40}},
    )
    return create_app(settings)  # add identity_provider=YourSsoProvider() for production


if __name__ == "__main__":
    uvicorn.run(app, factory=True, host="127.0.0.1", port=8000)
```

```bash
python serve.py
```

### Command-line interface

`cyberrange --help` lists every command. Exit codes: `0` ok, `1` a problem was found or the
platform refused, `2` missing or unreadable input.

| Command | Purpose |
|---|---|
| `cyberrange validate FILE` | Validate a topology document |
| `cyberrange diff OLD NEW` | Graph diff of two topology documents (`--exit-code` to fail on changes) |
| `cyberrange template list` / `template instantiate` | Browse and expand approved templates |
| `cyberrange compile` | Dry-run compile: placement, allocations and the execution plan |
| `cyberrange scenario run --out DIR` | Run a full simulated scenario and write a verified evidence package |
| `cyberrange verify PATH` | Verify an evidence package (directory or zip) |
| `cyberrange health` | Daily health check of the deployment |
| `cyberrange reconcile` | Compare provider truth with recorded resources (report only, never deletes) |
| `cyberrange serve` | Run the API and the designer |

`health` and `reconcile` read the same `CYBERRANGE_*` environment as the server, so run them
as the account that owns the data directory.

---

## 4. Features and URIs

All API routes are under `/api/v1`. Long operations (provision, reset, teardown, run start,
POC provisioning and release) answer `202` with a job; poll `GET /api/v1/jobs/{job_id}`. Send
an `Idempotency-Key` header on state-changing calls so a retry never acts twice. Errors are
`application/problem+json` with a stable `code`. A resource in another tenant is
indistinguishable from a missing one (404).

### Web designer

| Feature | URI |
|---|---|
| n8n-style drag-and-drop topology designer: node palette, typed links that refuse incompatible connections, template gallery, live validation badges and problems drawer, undo/redo, YAML import/export, revision history | `/designer/` |

### Catalog

| Feature | Method and URI |
|---|---|
| Approved component palette | `GET /catalog/components`, `GET /catalog/components/{component_id}` |
| Topology template gallery | `GET /catalog/templates`, `GET /catalog/templates/{template_id}` |
| Expand a template into a topology | `POST /catalog/templates/{template_id}/instantiate` |

### Topologies and revisions

| Feature | Method and URI |
|---|---|
| List or create topologies | `GET /topologies`, `POST /topologies` |
| Validate a document without storing it | `POST /topologies/validate` |
| Revisions of a topology; submit a new draft | `GET /topologies/{topology_id}/revisions`, `POST /topologies/{topology_id}/revisions` |
| Read or replace a draft revision | `GET /revisions/{revision_id}`, `PUT /revisions/{revision_id}` |
| Approve (freeze) or reject a revision | `POST /revisions/{revision_id}/approve`, `POST /revisions/{revision_id}/reject` |
| Re-validate against today's approvals | `GET /revisions/{revision_id}/diagnostics` |
| Graph diff between revisions | `GET /revisions/{revision_id}/diff` |

### Reservations

| Feature | Method and URI |
|---|---|
| Reserve and compile an approved revision for a time window | `POST /reservations` |
| List or read reservations | `GET /reservations`, `GET /reservations/{reservation_id}` |
| Approve, reject, extend, cancel | `POST /reservations/{reservation_id}/approve` · `/reject` · `/extend` · `/cancel` |
| The compiled execution plan | `GET /reservations/{reservation_id}/plan` |

### Ranges and jobs

| Feature | Method and URI |
|---|---|
| Provision a range; list ranges | `POST /ranges`, `GET /ranges` |
| Read a range | `GET /ranges/{range_id}` |
| Reset to checkpoint | `POST /ranges/{range_id}/reset` |
| Tear down and release | `POST /ranges/{range_id}/teardown` |
| Reconcile against provider truth (read-only) | `POST /ranges/{range_id}/reconcile` |
| Status of a long-running operation | `GET /jobs/{job_id}` |

### Test cases and runs

| Feature | Method and URI |
|---|---|
| Test-case catalog | `GET /testcases`, `GET /testcases/{test_case_id}` |
| Resolve a test case into an explained stimulus plan | `POST /testcases/{test_case_id}/resolve` |
| Request, list and read runs | `POST /runs`, `GET /runs`, `GET /runs/{run_id}` |
| Approve a run's manifest | `POST /runs/{run_id}/approve` |
| Start a run | `POST /runs/{run_id}/start` |
| Emergency stop | `POST /runs/{run_id}/stop` |
| Phase timeline, monitor events and stop record | `GET /runs/{run_id}/timeline` |

### Evidence and scoring

| Feature | Method and URI |
|---|---|
| Evidence package manifest, re-verified | `GET /runs/{run_id}/evidence` |
| Download the verified package (zip) | `GET /runs/{run_id}/evidence/export` |
| Scorecard with its validity qualification | `GET /runs/{run_id}/scorecard` |
| Re-ingest evidence the store refused during a run | `POST /runs/{run_id}/evidence/recover` |

The package format and how to verify it outside the platform:
[`docs/evidence-format.md`](docs/evidence-format.md).

### Access (VPN) and emergency controls

| Feature | Method and URI |
|---|---|
| Request your own VPN grant; list grants | `POST /reservations/{reservation_id}/access-grants`, `GET /reservations/{reservation_id}/access-grants` |
| Download your client configuration | `GET /access-grants/{grant_id}/config` |
| Revoke a grant | `DELETE /access-grants/{grant_id}` |
| Emergency disconnect: end all sessions, revoke all grants, quarantine | `POST /reservations/{reservation_id}/emergency-disconnect` |
| Quarantine state; lift a quarantine | `GET /reservations/{reservation_id}/quarantine`, `POST /reservations/{reservation_id}/quarantine/lift` |

### Proof-of-concept (POC) evaluations

| Feature | Method and URI |
|---|---|
| Charters: create, list, read | `POST /poc/charters`, `GET /poc/charters`, `GET /poc/charters/{charter_id}` |
| Charter approval flow | `POST /poc/charters/{charter_id}/submit` · `/approve` · `/reject` · `/revoke` |
| Provision under an approved charter | `POST /poc/reservations/{reservation_id}/provision` |
| Session state and stage gate | `GET /poc/reservations/{reservation_id}/session`, `GET /poc/reservations/{reservation_id}/gate` |
| Baseline and observations (attestations) | `POST /poc/reservations/{reservation_id}/baseline`, `/baseline/revoke`, `/observations` |
| Enforcement approval and switching | `POST /poc/reservations/{reservation_id}/enforcement/request` · `/approve` · `/enable` · `/disable` |
| POC runs | `POST /poc/reservations/{reservation_id}/runs`, `POST /poc/runs/{run_id}/start` |
| Vendor members | `GET`/`POST /poc/reservations/{reservation_id}/vendor-members` |
| Just-in-time vendor access | `GET`/`POST /poc/reservations/{reservation_id}/vendor-access`; `POST /poc/vendor-grants/{grant_id}/approve` · `/activate` · `/check` · `/revoke` |
| Six-step closeout | `GET /poc/reservations/{reservation_id}/closeout`; `POST .../closeout/revoke-vendor-access` · `/evidence-retained` · `/restore` · `/secrets-removed` · `/licences-removed` · `/release` |
| Two-candidate bake-off | `POST /poc/bakeoffs`, `GET /poc/bakeoffs/{bakeoff_id}`, `POST /poc/bakeoffs/{bakeoff_id}/compare` |

### Governance

| Feature | Method and URI |
|---|---|
| Liveness (no identity needed) | `GET /health` |
| Active policy bundle version and hash | `GET /policy` |
| The tenant's hash-chained audit trail | `GET /audit` |

---

## 5. Typical workflow

1. **Design** a topology in the designer, or instantiate a template
   (`POST /catalog/templates/{id}/instantiate`), then save it as a draft revision.
2. **Approve** the revision (`POST /revisions/{id}/approve`). Approved revisions are immutable
   and content-hashed; layout positions are not part of the hash.
3. **Reserve** it for a time window (`POST /reservations`), naming the trainees who need VPN
   access, and have a range operator approve the reservation.
4. **Provision** the range (`POST /ranges`) and poll the job until the range is `active`.
5. **Give access:** each user requests a grant and downloads their VPN config.
6. **Pick a test case** and resolve it (`POST /testcases/{id}/resolve`). The plan explains
   every choice; a missing binding becomes `NEEDS_AUTHORING`, never a silent substitute.
7. **Run** it: request, approve the manifest, start. Monitors stop the run and mark it invalid
   on a path violation, target-health breach, configuration drift or evidence-store failure.
8. **Collect evidence:** read the scorecard and export the verified package.
9. **Tear down** the range (`POST /ranges/{id}/teardown`). Access is revoked first, only
   recorded resources are removed, and evidence is never erased.

---

## 6. Operations

Step-by-step runbooks, written against the real CLI and API commands:

| Runbook | When |
|---|---|
| [`docs/runbooks/daily-health-check.md`](docs/runbooks/daily-health-check.md) | Every day |
| [`docs/runbooks/pre-event-readiness.md`](docs/runbooks/pre-event-readiness.md) | Before a training event or POC |
| [`docs/runbooks/emergency-response.md`](docs/runbooks/emergency-response.md) | Something is wrong during a run |
| [`docs/runbooks/closeout.md`](docs/runbooks/closeout.md) | After an event, including evidence recovery |
| [`docs/runbooks/live-vcenter-smoke.md`](docs/runbooks/live-vcenter-smoke.md) | Before first use of a real vCenter site |

---

## 7. Further reading

| Document | Contents |
|---|---|
| [`docs/acceptance.md`](docs/acceptance.md) | Each acceptance gate, the tests that demonstrate it, and what still needs real infrastructure |
| [`docs/providers/esxi.md`](docs/providers/esxi.md) | vCenter provider details: privileges, placement, reconciliation, teardown |
| [`docs/evidence-format.md`](docs/evidence-format.md) | Evidence package layout, digest rule and an external verifier |
| [`docs/openapi.json`](docs/openapi.json) | The complete API contract |
| [`docs/plan/implementation-plan.md`](docs/plan/implementation-plan.md), [`docs/plan/amendments.md`](docs/plan/amendments.md) | Scope and design |
| [`CLAUDE.md`](CLAUDE.md), [`docs/process.md`](docs/process.md), [`docs/tasks/BACKLOG.md`](docs/tasks/BACKLOG.md) | Engineering conventions, delivery process and task status |
