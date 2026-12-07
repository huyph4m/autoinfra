"""Operator CLI (task T18; plan §12 runbooks, §13 acceptance, §14 first-30-days exercise).

``cyberrange <command>`` with argparse only (no extra dependency). Every command prints one
JSON document on stdout (sorted keys, so output is diff-able) and a short human line on
stderr. Exit codes are stable:

* ``0`` - the command succeeded and, for checks, everything passed;
* ``1`` - the command ran and found a problem (invalid topology, failed verification, an
  unhealthy deployment, an orphaned resource, a scenario that did not end valid) or the
  platform refused it with a :class:`~cyberrange.domain.CyberRangeError`;
* ``2`` - usage error, or an input that does not exist or cannot be read (argparse's own code
  for bad flags). One rule for every command: an input that can be read but is malformed
  (a bad topology document, a directory that is not an evidence package) is a problem found,
  exit 1, never 2.

Commands:

``validate FILE``                  validate a topology document (T04 rules, catalog approvals)
``diff OLD NEW``                   graph diff between two topology documents
``template list`` / ``template instantiate NAME``
``compile FILE``                   compile to an execution plan on an in-memory deployment and
                                   discard everything (dry run: nothing is provisioned)
``scenario run``                   a full simulated scenario (template -> provision -> run ->
                                   evidence -> teardown) writing a verifiable evidence package
``verify PATH``                    verify an evidence package directory or zip
``health``                         daily health check of the configured deployment
``reconcile``                      orphan reconciliation report (read-only; never deletes)
``serve``                          run the API (``uvicorn cyberrange.api:create_app --factory``)

``health`` and ``reconcile`` read the same environment as the API
(``CYBERRANGE_STORAGE``, ``_DATA_DIR``, ``_INVENTORY_FILE``, ``_ESXI_REAL_SITES``) so they look
at the deployment the API serves; flags override it. ``scenario run`` and ``compile`` are
always simulated, use the in-repo mock site (or the inventory you pass) with a fixed
simulation clock and sequential IDs, and never contact real infrastructure.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from cyberrange import __version__
from cyberrange.api import Services, Settings, build_services
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AuditEvent,
    AuditOutcome,
    CyberRangeError,
    DomainValidationError,
    EvidenceValidity,
    FixedClock,
    IdPrefix,
    Principal,
    RandomIdFactory,
    RangeState,
    Role,
    RunState,
    SequentialIdFactory,
    SettingApply,
    SystemClock,
    TimeWindow,
    Topology,
    looks_like_secret_value,
)
from cyberrange.evidence import verify_package_dir, verify_package_zip
from cyberrange.evidence.package import ARTIFACT_DIR, PACKAGE_JSON
from cyberrange.inventory import ReservationState
from cyberrange.platform_settings import (
    SETTINGS_CATALOG,
    InMemorySettingsStore,
    PlatformSettingsService,
    SettingNotEditableError,
    SettingNotFoundError,
    SettingsStore,
    SqliteSettingsStore,
    StoredSettingInvalidError,
    extract_entry_value,
    resolve_effective_settings,
)
from cyberrange.runs import RunRequest
from cyberrange.testcases import ResolutionStatus, ResolveRequest
from cyberrange.topology import diff_topologies, validate_topology

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

SCENARIO_TENANT = "tenant-a"
SCENARIO_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}
HEALTH_WINDOW = timedelta(hours=4)
EXPIRY_WARNING = timedelta(hours=1)

ServicesFactory = Callable[[Mapping[str, str]], Services]
"""Builds the deployment for ``health`` / ``reconcile`` from an environment mapping. Tests
inject one; the default builds the API composition root from :meth:`Settings.from_env`."""


class CliUsageError(Exception):
    """An input the command cannot use (bad file, bad variable); exit code 2."""


@dataclass
class Context:
    stdout: TextIO
    stderr: TextIO
    environ: Mapping[str, str]
    services_factory: ServicesFactory

    def emit(self, document: Mapping[str, Any]) -> None:
        self.stdout.write(json.dumps(document, indent=2, sort_keys=True, default=str) + "\n")

    def note(self, line: str) -> None:
        self.stderr.write(line + "\n")


# ---------------------------------------------------------------------------- helpers


def _read(path: str) -> str:
    try:
        return Path(path).read_text("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliUsageError(f"cannot read {path}: {type(exc).__name__}") from exc


def _load_topology(path: str) -> Topology:
    """Parse a topology document (YAML or JSON); a bad document is a validation error."""
    text = _read(path)
    return Topology.from_json(text) if path.endswith(".json") else Topology.from_yaml(text)


def _parse_variables(pairs: Sequence[str]) -> dict[str, Any]:
    """``key=value`` pairs; ``true``/``false`` are booleans and digits are integers."""
    out: dict[str, Any] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise CliUsageError(f"variable {pair!r} is not key=value")
        if key in out:
            raise CliUsageError(f"variable {key!r} given twice")
        if raw in ("true", "false"):
            out[key] = raw == "true"
        elif raw.lstrip("-").isdigit():
            out[key] = int(raw)
        else:
            out[key] = raw
    return out


def _parse_start(raw: str | None) -> datetime:
    if raw is None:
        return DEFAULT_EPOCH
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CliUsageError(f"--start {raw!r} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise CliUsageError("--start needs a timezone (for example 2026-01-01T00:00:00Z)")
    return parsed


def _diagnostics(report: Any) -> dict[str, Any]:
    return {
        "ok": report.ok,
        "topology_hash": report.topology_hash,
        "error_count": len(report.errors),
        "warning_count": len(report.warnings),
        "diagnostics": [d.to_data() for d in report.diagnostics],
    }


def _simulation_services(
    *,
    data_dir: Path | None,
    inventory: str | None,
    clock: FixedClock,
    tenant: str = SCENARIO_TENANT,
) -> Services:
    """An in-memory deployment on the simulation clock (never real infrastructure). The
    given tenant gets a generous quota so the dry run is never blocked by a limit."""
    settings = Settings(
        storage="memory",
        data_dir=data_dir,
        identity="none",
        job_executor="inline",
        inventory_file=Path(inventory) if inventory else None,
        tenant_quotas={tenant: SCENARIO_QUOTA},
    )
    return build_services(settings, clock=clock, ids=SequentialIdFactory())


def _default_services(environ: Mapping[str, str]) -> Services:
    env = dict(environ)
    env.setdefault("CYBERRANGE_JOB_EXECUTOR", "inline")
    return build_services(Settings.from_env(env))


@contextmanager
def _deployment(ctx: Context, overrides: Mapping[str, str]) -> Iterator[Services]:
    env = {**ctx.environ, **overrides}
    services = ctx.services_factory(env)
    try:
        yield services
    finally:
        services.close()


# ------------------------------------------------------------------------- validate/diff


def cmd_validate(args: argparse.Namespace, ctx: Context) -> int:
    topology = _load_topology(args.file)
    report = validate_topology(topology, ComponentCatalog.load_default())
    ctx.emit(_diagnostics(report))
    ctx.note(
        f"{'valid' if report.ok else 'INVALID'}: "
        f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)"
    )
    return EXIT_OK if report.ok else EXIT_FAILED


def cmd_diff(args: argparse.Namespace, ctx: Context) -> int:
    diff = diff_topologies(_load_topology(args.old), _load_topology(args.new))
    ctx.emit(
        {
            "old_hash": diff.old_hash,
            "new_hash": diff.new_hash,
            "empty": diff.is_empty,
            "summary": diff.summary(),
            "changes": [c.to_data() for c in diff.changes],
        }
    )
    ctx.note(diff.render().splitlines()[0])
    return EXIT_FAILED if (args.exit_code and not diff.is_empty) else EXIT_OK


# ------------------------------------------------------------------------------ templates


def cmd_template_list(args: argparse.Namespace, ctx: Context) -> int:
    gallery = TemplateCatalog.load_default().gallery()
    ctx.emit({"templates": list(gallery), "count": len(gallery)})
    return EXIT_OK


def cmd_template_instantiate(args: argparse.Namespace, ctx: Context) -> int:
    templates = TemplateCatalog.load_default()
    variables = _parse_variables(args.var)
    topology, report = templates.instantiate_validated(
        args.name, variables, tenant=args.tenant, name=args.topology_name
    )
    text = topology.to_yaml()
    if args.output:
        try:
            Path(args.output).write_text(text, "utf-8")
        except OSError as exc:
            raise CliUsageError(f"cannot write {args.output}: {type(exc).__name__}") from exc
    else:
        ctx.stdout.write(text)
    ctx.note(
        f"instantiated {args.name}: {len(report.errors)} error(s), "
        f"{len(report.warnings)} warning(s)" + (f" -> {args.output}" if args.output else "")
    )
    return EXIT_OK if report.ok else EXIT_FAILED


# --------------------------------------------------------------------------------- compile


def cmd_compile(args: argparse.Namespace, ctx: Context) -> int:
    """Dry run: approve the revision and compile it in a throwaway in-memory deployment.

    The compile reserves and allocates in that deployment's own stores and no adapter is
    called, so nothing outside this process is touched and nothing outlives it."""
    topology = _load_topology(args.file)
    clock = FixedClock(DEFAULT_EPOCH)
    services = _simulation_services(
        data_dir=None, inventory=args.inventory, clock=clock, tenant=topology.tenant
    )
    try:
        report = validate_topology(topology, services.components)
        if not report.ok:
            ctx.emit({"compiled": False, **_diagnostics(report)})
            ctx.note(f"INVALID: {len(report.errors)} error(s); nothing compiled")
            return EXIT_FAILED
        draft = services.revisions.submit(topology, actor="cli-author")
        revision = services.revisions.approve(draft.id, actor="cli-approver")
        start = clock.now() + timedelta(days=1)
        window = TimeWindow(start=start, end=start + timedelta(hours=args.hours))
        result = services.compiler.compile(revision, window=window, actor="cli-operator")
        plan = result.plan
        ctx.emit(
            {
                "compiled": True,
                "dry_run": True,
                "plan_id": plan.id,
                "plan_hash": plan.compute_hash(),
                "site": plan.site,
                "provider": plan.provider,
                "adapters": [a.to_data() for a in plan.adapters],
                "steps": [
                    {
                        "id": s.id,
                        "stage": s.stage.value,
                        "operation": s.operation,
                        "target": s.target,
                        "depends_on": list(s.depends_on),
                    }
                    for s in plan.steps
                ],
                "teardown_steps": [
                    {"stage": s.stage.value, "operation": s.operation, "target": s.target}
                    for s in plan.teardown.steps
                ],
                "allocations": [
                    {"kind": a.kind.value, "purpose": a.purpose, "value": a.value}
                    for a in sorted(result.allocations, key=lambda a: (a.kind.value, a.purpose))
                ],
                "connectivity": {
                    "allowed": [p.to_data() for p in plan.connectivity.allowed],
                    "prohibited": [p.to_data() for p in plan.connectivity.prohibited],
                },
            }
        )
        ctx.note(
            f"compiled {len(plan.steps)} step(s) for {plan.site}; dry run, nothing provisioned"
        )
        return EXIT_OK
    finally:
        services.close()


# --------------------------------------------------------------------------------- scenario


def _approver(role: Role) -> Principal:
    return Principal(id=f"cli-approver-{role.value}", tenant=SCENARIO_TENANT, roles=(role,))


def _snapshot_receipts(services: Services, plan: Any, revision: Any, reservation_id: str) -> Any:
    """The provisioning snapshot receipt of each endpoint, for snapshot-before techniques."""
    case = services.test_cases.get(plan.test_case.test_case_id, plan.test_case.number).test_case
    if not any(q.snapshot_required for q in case.requirements):
        return {}
    wanted = {n.id for n in revision.topology.nodes if n.role.value == "endpoint"}
    found: dict[str, str] = {}
    for receipt in services.compute_receipts.receipts(reservation_id=reservation_id):
        if receipt.operation == "compute.workload.snapshot" and receipt.target in wanted:
            found[receipt.target] = receipt.id
    return found


def cmd_scenario_run(args: argparse.Namespace, ctx: Context) -> int:
    """A full simulated scenario that ends with a verified evidence package on disk."""
    out = Path(args.out)
    start = _parse_start(args.start)
    variables = _parse_variables(args.var)
    work = out / "work"
    try:
        work.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CliUsageError(f"cannot create {out}: {type(exc).__name__}") from exc
    clock = FixedClock(start)
    services = _simulation_services(data_dir=work, inventory=args.inventory, clock=clock)
    steps: list[str] = []
    try:
        topology, report = services.templates.instantiate_validated(
            args.template, variables, tenant=SCENARIO_TENANT
        )
        if not report.ok:
            ctx.emit({"ok": False, "stage": "validate", **_diagnostics(report)})
            ctx.note("scenario failed: the instantiated topology is invalid")
            return EXIT_FAILED
        steps.append("validated")
        draft = services.revisions.submit(topology, actor="cli-author")
        revision = services.revisions.approve(draft.id, actor="cli-approver")
        window_start = start + timedelta(days=1)
        window = TimeWindow(start=window_start, end=window_start + timedelta(hours=4))
        compiled = services.compiler.compile(revision, window=window, actor="cli-operator")
        services.reservations.approve(compiled.reservation.id, actor="cli-operator")
        reservation_id = compiled.plan.reservation_id
        steps.append("compiled")
        provisioned = services.lifecycle.provision(compiled.plan, actor="cli-operator")
        if provisioned.state is not RangeState.ACTIVE:
            return _scenario_abort(
                ctx, services, provisioned.range.id, steps, "provision",
                f"range ended {provisioned.state.value}",
            )  # fmt: skip
        range_id = provisioned.range.id
        steps.append("provisioned")

        resolution = services.resolver.resolve(
            ResolveRequest(
                test_case_id=args.test_case, topology_revision=revision, site=compiled.plan.site
            )
        )
        if resolution.status is not ResolutionStatus.RESOLVED or resolution.plan is None:
            return _scenario_abort(
                ctx, services, range_id, steps, "resolve",
                f"test case {args.test_case} is {resolution.status.value}: "
                + ", ".join(sorted({r.code for r in resolution.rejections})),
            )  # fmt: skip
        steps.append("resolved")

        clock.set(window_start)  # the reservation window opens
        requester = Principal(id="cli-trainer", tenant=SCENARIO_TENANT, roles=(Role.TRAINER,))
        request = RunRequest(
            idempotency_key=f"cli-scenario-{reservation_id}",
            requested_by=requester,
            plan=resolution.plan,
            topology_revision=revision,
            reservation_id=reservation_id,
            site=compiled.plan.site,
            seed=args.seed,
            starts_at=window_start,
            range_id=range_id,
            snapshot_receipts=_snapshot_receipts(
                services, resolution.plan, revision, reservation_id
            ),
        )
        record = services.controller.request_run(request)
        decision = services.controller.approval_decision(record.id)
        if decision is not None:
            for role in decision.required_approver_roles:
                services.approvals.approve(
                    record.approval_request_id,
                    approver=_approver(role),
                    role=role,
                    subject_hash=record.manifest.compute_hash(),
                )
        record = services.controller.refresh_approvals(record.id)
        record = services.controller.start(record.id)
        steps.append("run")

        result = record.result
        package_dir = Path(result.package_dir) if result and result.package_dir else None
        verification = verify_package_dir(package_dir) if package_dir else None
        if package_dir is not None:
            final_dir = out / "evidence" / record.id
            final_dir.parent.mkdir(parents=True, exist_ok=True)
            _copy_package(package_dir, final_dir)
            archive = out / f"evidence-{record.id}.zip"
            _zip_package(final_dir, archive)
            zip_check = verify_package_zip(archive)
        else:
            final_dir, archive, zip_check = None, None, None
        torn = services.lifecycle.teardown(range_id, actor="cli-operator")
        steps.append("torn_down")
        clean = (
            torn.state is RangeState.ARCHIVED
            and torn.reconciliation.clean
            and services.provider.inventory(reservation_id, owned_only=True) == ()
            and services.allocations.list(reservation_id=reservation_id) == ()
            and services.reservations.get(reservation_id).state is ReservationState.RELEASED
        )
        chain = services.audit.verify_chain()
        valid = result is not None and result.validity is EvidenceValidity.VALID
        ok = bool(
            record.state is RunState.CLOSED
            and valid
            and verification is not None
            and verification.ok
            and zip_check is not None
            and zip_check.ok
            and clean
            and chain.ok
        )
        ctx.emit(
            {
                "ok": ok,
                "template": args.template,
                "test_case": args.test_case,
                "reservation_id": reservation_id,
                "range_id": range_id,
                "run_id": record.id,
                "run_state": record.state.value,
                "end_condition": record.end_condition.value if record.end_condition else None,
                "validity": result.validity.value if result else None,
                "package_id": result.package_id if result else None,
                "package_digest": result.package_digest if result else None,
                "package_dir": str(final_dir) if final_dir else None,
                "package_zip": str(archive) if archive else None,
                "package_verified": bool(verification and verification.ok),
                "zip_verified": bool(zip_check and zip_check.ok),
                "teardown_state": torn.state.value,
                "teardown_clean": clean,
                "audit_chain_ok": chain.ok,
                "audit_records": chain.checked,
                "steps": steps,
            }
        )
        ctx.note(
            f"scenario {'ok' if ok else 'FAILED'}: run {record.id} "
            f"{result.validity.value if result else 'no-result'}"
            + (f", package {archive}" if archive else "")
        )
        return EXIT_OK if ok else EXIT_FAILED
    finally:
        services.close()


def _scenario_abort(
    ctx: Context, services: Services, range_id: str, steps: list[str], stage: str, reason: str
) -> int:
    """A scenario stage failed: tear the range down (nothing is left behind) and report."""
    torn = services.lifecycle.teardown(range_id, actor="cli-operator")
    ctx.emit(
        {
            "ok": False,
            "stage": stage,
            "reason": reason,
            "range_id": range_id,
            "teardown_state": torn.state.value,
            "steps": steps,
        }
    )
    ctx.note(f"scenario failed at {stage}: {reason}")
    return EXIT_FAILED


def _copy_package(source: Path, target: Path) -> None:
    """Copy a package directory file by file (the package is plain files)."""
    if target.exists():
        raise DomainValidationError(
            "the evidence directory already exists; refusing to overwrite evidence",
            code="evidence_dir_exists",
            details={"path": str(target)},
        )
    (target / ARTIFACT_DIR).mkdir(parents=True)
    (target / PACKAGE_JSON).write_bytes((source / PACKAGE_JSON).read_bytes())
    for item in sorted((source / ARTIFACT_DIR).glob("*")):
        (target / ARTIFACT_DIR / item.name).write_bytes(item.read_bytes())


def _zip_package(root: Path, archive: Path) -> None:
    import zipfile

    if archive.exists():
        raise DomainValidationError(
            "the evidence archive already exists; refusing to overwrite evidence",
            code="evidence_archive_exists",
            details={"path": str(archive)},
        )
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(root / PACKAGE_JSON, PACKAGE_JSON)
        for item in sorted((root / ARTIFACT_DIR).glob("*")):
            z.write(item, f"{ARTIFACT_DIR}/{item.name}")


# ---------------------------------------------------------------------------------- verify


def cmd_verify(args: argparse.Namespace, ctx: Context) -> int:
    path = Path(args.path)
    if not path.exists():
        raise CliUsageError(f"{args.path} does not exist")
    try:
        verification = verify_package_dir(path) if path.is_dir() else verify_package_zip(path)
    except DomainValidationError as exc:
        # Readable but not a package (no package.json): a problem found in the input, exit 1.
        ctx.emit({"ok": False, "package_id": "unknown", "problems": [exc.code]})
        ctx.note(f"FAILED: {args.path} is not an evidence package ({exc.code})")
        return EXIT_FAILED
    ctx.emit(
        {
            "ok": verification.ok,
            "package_id": verification.package_id,
            "problems": list(verification.problems),
        }
    )
    ctx.note("verified" if verification.ok else f"FAILED: {', '.join(verification.problems)}")
    return EXIT_OK if verification.ok else EXIT_FAILED


# --------------------------------------------------------------------------- reconcile/health


def reconcile_report(services: Services) -> dict[str, Any]:
    """Provider truth against the control plane's records, per site. Read-only: it reports
    orphans (owned by a reservation nobody tracks, or unrecorded) and missing resources; it
    never deletes anything (removal is teardown's job, scoped to one reservation)."""
    ranges = services.workflow_store.list_ranges()
    sites: list[dict[str, Any]] = []
    for site in sorted(services.sites):
        here = [r for r in ranges if r.site == site]
        if here:
            report = services.lifecycle.reconcile_site(site)
            orphans = [f.to_data() for f in report.orphans]
            missing = [f.to_data() for f in report.missing]
            matched = len(report.matched)
        else:
            rows = services.sites[site].backend.inventory(owned_only=True)
            orphans = [
                {
                    "resource_id": r.id,
                    "kind": r.kind,
                    "name": r.name,
                    "reservation_id": r.reservation_id,
                    "status": "orphan",
                }
                for r in rows
            ]
            missing, matched = [], 0
        sites.append(
            {
                "site": site,
                "clean": not orphans and not missing,
                "orphans": orphans,
                "missing": missing,
                "matched": matched,
                "ranges": [
                    {"range_id": r.id, "state": services.lifecycle.range_state(r.id).value}
                    for r in here
                ],
            }
        )
    return {"clean": all(s["clean"] for s in sites), "sites": sites}


def cmd_reconcile(args: argparse.Namespace, ctx: Context) -> int:
    with _deployment(ctx, _deployment_overrides(args)) as services:
        report = reconcile_report(services)
    ctx.emit(report)
    orphans = sum(len(s["orphans"]) for s in report["sites"])
    missing = sum(len(s["missing"]) for s in report["sites"])
    ctx.note(
        "reconciliation clean"
        if report["clean"]
        else f"RECONCILIATION FINDINGS: {orphans} orphan(s), {missing} missing; nothing was changed"
    )
    return EXIT_OK if report["clean"] else EXIT_FAILED


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


NOT_CHECKED = (
    "time synchronization of real hosts",
    "VPN gateway reachability",
    "real collector reachability",
    "physical appliance pool state",
)


def health_report(services: Services) -> dict[str, Any]:
    """The daily health check (plan §12): every signal the control plane can read itself,
    and an explicit list of what it cannot (so nobody assumes it was checked)."""
    now = services.clock.now()
    checks: list[dict[str, str]] = []
    checks.append(_check("policy", "ok", f"policy bundle {services.policy.ref.version} loaded"))
    checks.append(_check("inventory", "ok", f"{len(services.inventory.sites)} site(s) loaded"))
    in_memory = services.settings.storage == "memory"
    checks.append(
        _check(
            "storage",
            "warn" if in_memory else "ok",
            "this process holds no state, so every other check is vacuous; set "
            "CYBERRANGE_STORAGE=sqlite and CYBERRANGE_DATA_DIR"
            if in_memory
            else "durable (sqlite) storage",
        )
    )

    for inv_site in services.inventory.sites:
        infra = services.sites.get(inv_site.name)
        if infra is None:
            checks.append(_check(f"site:{inv_site.name}", "fail", "site is not composed"))
            continue
        families = {a.family for a in infra.platform_adapters}
        absent = sorted(f.value for f in inv_site.adapter_families if f not in families)
        checks.append(
            _check(
                f"adapter_families:{inv_site.name}",
                "warn" if absent else "ok",
                f"declared by the site but no adapter is composed: {', '.join(absent)} "
                "(plans that need it are refused at compile time)"
                if absent
                else "every declared family has an adapter",
            )
        )
        for adapter in (*infra.platform_adapters, *infra.stimulus_adapters):
            health = adapter.health()
            status = {"healthy": "ok", "degraded": "warn"}.get(health.status.value, "fail")
            bad = [c.name for c in health.checks if c.status.value != "healthy"]
            checks.append(
                _check(
                    f"adapter:{inv_site.name}:{adapter.name}",
                    status,
                    health.status.value + (f" ({', '.join(bad)})" if bad else ""),
                )
            )
        free = services.reservations.availability(
            inv_site.name, TimeWindow(start=now, end=now + HEALTH_WINDOW)
        )
        exhausted = free.free_capacity.vcpu <= 0
        checks.append(
            _check(
                f"capacity:{inv_site.name}",
                "fail" if exhausted else "warn" if free.maintenance_conflict else "ok",
                f"free vcpu {free.free_capacity.vcpu}, memory_mb {free.free_capacity.memory_mb}, "
                f"storage_gb {free.free_capacity.storage_gb} for the next 4h"
                + ("; maintenance window conflicts" if free.maintenance_conflict else ""),
            )
        )

    records = services.reservations.list()
    overdue = sorted(
        r.id for r in records if r.state is ReservationState.HELD and r.occupancy.end <= now
    )
    checks.append(
        _check(
            "reservation_expiry",
            "fail" if overdue else "ok",
            f"held past expiry (expiry sweep overdue): {', '.join(overdue)}"
            if overdue
            else "no reservation is held past its expiry",
        )
    )
    stale, expiring = [], []
    for record in records:
        for grant in services.access.grants(record.id):
            if grant.status.value != "active":
                continue
            if grant.expires_at <= now:
                stale.append(grant.id)
            elif grant.expires_at <= now + EXPIRY_WARNING:
                expiring.append(grant.id)
    checks.append(
        _check(
            "access_grants",
            "fail" if stale else "warn" if expiring else "ok",
            (f"active past expiry: {', '.join(sorted(stale))}. " if stale else "")
            + (f"expiring within 1h: {len(expiring)}" if expiring else "")
            or "no stale or soon-expiring grant",
        )
    )
    stuck = [
        (r.id, services.lifecycle.range_state(r.id).value)
        for r in services.workflow_store.list_ranges()
        if services.lifecycle.range_state(r.id) in (RangeState.TEARDOWN, RangeState.EXPIRING)
    ]
    checks.append(
        _check(
            "ranges",
            "warn" if stuck else "ok",
            "needs an operator (teardown not finished): "
            + ", ".join(f"{rid}={state}" for rid, state in sorted(stuck))
            if stuck
            else "no range is waiting on teardown",
        )
    )
    chain = services.audit.verify_chain()
    checks.append(
        _check(
            "audit_chain",
            "ok" if chain.ok else "fail",
            f"{chain.checked} record(s) verified"
            if chain.ok
            else f"chain broken at sequence {chain.first_bad_sequence}: {chain.code}",
        )
    )
    reconciliation = reconcile_report(services)
    findings = [
        f"{s['site']}: {len(s['orphans'])} orphan(s), {len(s['missing'])} missing"
        for s in reconciliation["sites"]
        if not s["clean"]
    ]
    checks.append(
        _check(
            "orphans",
            "fail" if findings else "ok",
            "; ".join(findings) if findings else "no orphaned or missing resource",
        )
    )
    overridden_env = [o.to_data() for o in services.platform_settings.overridden_env_vars()]
    checks.append(
        _check(
            "settings_overrides",
            "warn" if overridden_env else "ok",
            "stored platform settings override environment variable(s): "
            + ", ".join(f"{o['variable']} ({o['key']})" for o in overridden_env)
            if overridden_env
            else "no environment variable is overridden by stored settings",
        )
    )
    failed = [c for c in checks if c["status"] == "fail"]
    return {
        "healthy": not failed,
        "checked_at": now.isoformat(),
        "checks": checks,
        "failed": [c["name"] for c in failed],
        "overridden_env_vars": overridden_env,
        "not_checked": list(NOT_CHECKED),
    }


def cmd_health(args: argparse.Namespace, ctx: Context) -> int:
    with _deployment(ctx, _deployment_overrides(args)) as services:
        report = health_report(services)
    ctx.emit(report)
    counts = {
        s: sum(1 for c in report["checks"] if c["status"] == s) for s in ("ok", "warn", "fail")
    }
    ctx.note(
        f"{'healthy' if report['healthy'] else 'UNHEALTHY'}: "
        f"{counts['ok']} ok, {counts['warn']} warn, {counts['fail']} fail"
    )
    return EXIT_OK if report["healthy"] else EXIT_FAILED


def _deployment_overrides(args: argparse.Namespace) -> dict[str, str]:
    out: dict[str, str] = {}
    if args.data_dir:
        out["CYBERRANGE_DATA_DIR"] = args.data_dir
        out.setdefault("CYBERRANGE_STORAGE", "sqlite")
    if args.storage:
        out["CYBERRANGE_STORAGE"] = args.storage
    if args.inventory:
        out["CYBERRANGE_INVENTORY_FILE"] = args.inventory
    return out


# -------------------------------------------------------------------------------- settings


@contextmanager
def _open_settings_store(base: Settings) -> Iterator[tuple[SettingsStore, Path | None]]:
    if base.storage == "sqlite":
        assert base.data_dir is not None
        root = Path(base.data_dir)
        root.mkdir(parents=True, exist_ok=True)
        store: SettingsStore = SqliteSettingsStore(root / "settings.db")
        try:
            yield store, root
        finally:
            store.close()
    else:
        root_opt = Path(base.data_dir) if base.data_dir is not None else None
        mem = InMemorySettingsStore()
        try:
            yield mem, root_opt
        finally:
            mem.close()


def _offline_settings_service(
    base: Settings,
    store: SettingsStore,
    data_dir: Path | None,
    environ: Mapping[str, str],
) -> tuple[PlatformSettingsService, list[Callable[[], None]]]:
    """Build ``PlatformSettingsService`` directly from disk/env without a running API server."""
    from cyberrange.audit import InMemoryAuditStore, SqliteAuditStore
    from cyberrange.connections.store import InMemoryConnectionStore, SqliteConnectionStore
    from cyberrange.identity import InMemoryUserStore, SqliteUserStore, UserStatus

    closers: list[Callable[[], None]] = []
    sqlite = base.storage == "sqlite" and data_dir is not None
    try:
        resolution = resolve_effective_settings(
            base, store=store, data_dir=data_dir, environ=environ
        )
        if sqlite and data_dir is not None and (data_dir / "users.db").is_file():
            users = SqliteUserStore(data_dir / "users.db")
            closers.append(users.close)
        else:
            users = InMemoryUserStore()  # type: ignore[assignment]
        if sqlite and data_dir is not None and (data_dir / "connections.db").is_file():
            conns = SqliteConnectionStore(data_dir / "connections.db")
            closers.append(conns.close)
        else:
            conns = InMemoryConnectionStore()  # type: ignore[assignment]
        if sqlite and data_dir is not None:
            audit = SqliteAuditStore(data_dir / "audit.db")
            closers.append(audit.close)
        else:
            audit = InMemoryAuditStore()  # type: ignore[assignment]
        service = PlatformSettingsService(
            resolution=resolution,
            store=store,
            data_dir=data_dir,
            clock=SystemClock(),
            ids=RandomIdFactory(),
            audit=audit,
            environ=environ,
            has_platform_admin=lambda: any(
                u.platform_admin and u.status is UserStatus.ACTIVE for u in users.list_users()
            ),
            connections_provider=conns.list_all,
        )
        return service, closers
    except BaseException:
        for closer in reversed(closers):
            closer()
        raise


def _cli_setting_dict(state: Any) -> dict[str, Any]:
    e = state.entry
    return {
        "key": e.key,
        "settings_field": e.settings_field,
        "section": e.section,
        "page": e.page,
        "label": e.label,
        "description": e.description,
        "value_type": e.value_type.value,
        "bounds": e.bounds.to_data(),
        "default": e.default,
        "source_variables": list(e.source_variables),
        "apply": e.apply.value,
        "editable": e.editable,
        "sensitive": e.sensitive,
        "source": state.source.value,
        "effective_value": state.effective_value,
        "stored_value": state.stored_value,
        "has_stored_value": state.has_stored_value,
        "revision": state.revision,
        "change_id": state.change_id,
        "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        "updated_by": state.updated_by,
        "secret_resolved": state.secret_resolved,
    }


def cmd_settings_list(args: argparse.Namespace, ctx: Context) -> int:
    env = {**ctx.environ, **_deployment_overrides(args)}
    base = Settings.from_env(env)
    with _open_settings_store(base) as (store, data_dir):
        service, closers = _offline_settings_service(base, store, data_dir, env)
        try:
            states = service.list_settings_as_system()
            filtered = [
                _cli_setting_dict(s)
                for s in states
                if (args.page is None or s.entry.page == args.page)
                and (args.apply is None or s.entry.apply.value == args.apply)
                and (args.source is None or s.source.value == args.source)
            ]
            overridden = [o.to_data() for o in service.overridden_env_vars()]
        finally:
            for closer in reversed(closers):
                closer()
    ctx.emit(
        {
            "count": len(filtered),
            "settings": filtered,
            "overridden_env_vars": overridden,
        }
    )
    ctx.note(f"{len(filtered)} setting(s)")
    return EXIT_OK


def cmd_settings_get(args: argparse.Namespace, ctx: Context) -> int:
    env = {**ctx.environ, **_deployment_overrides(args)}
    base = Settings.from_env(env)
    with _open_settings_store(base) as (store, data_dir):
        service, closers = _offline_settings_service(base, store, data_dir, env)
        try:
            state = service.get_setting_as_system(args.key)
            payload = _cli_setting_dict(state)
        finally:
            for closer in reversed(closers):
                closer()
    ctx.emit(payload)
    ctx.note(f"{args.key}: source={payload['source']} apply={payload['apply']}")
    return EXIT_OK


def cmd_settings_unset(args: argparse.Namespace, ctx: Context) -> int:
    """Remove a stored setting directly from ``settings.db`` without starting services, so an
    operator can recover even when a stored value no longer validates at start-up (T70 c7)."""
    from cyberrange.audit import SqliteAuditStore

    env = {**ctx.environ, **_deployment_overrides(args)}
    base = Settings.from_env(env)
    key: str = args.key
    with _open_settings_store(base) as (store, data_dir):
        entry = SETTINGS_CATALOG.get(key)
        stored_exists = store.has_key(key)
        if entry is None and not stored_exists:
            raise SettingNotFoundError(f"setting {key!r} not found", details={"key": key})
        if (
            entry is not None
            and not stored_exists
            and (entry.apply is SettingApply.DEPLOYMENT or not entry.editable)
        ):
            raise SettingNotEditableError(
                f"setting {key!r} is not editable",
                details={"key": key, "apply": entry.apply.value},
            )
        old_val: Any = None
        if stored_exists:
            try:
                prev = store.get(key)
                old_val = prev.value if prev is not None else None
            except StoredSettingInvalidError:
                old_val = None  # corrupt or unparseable stored value: never echo it

        had_stored, new_rev = store.unset(key)
        fallback_val = (
            extract_entry_value(base, entry)
            if entry is not None and entry.settings_field is not None
            else None
        )

        if base.storage == "sqlite" and data_dir is not None:
            audit_old = (
                f"wg-public:{old_val}"
                if key == "access_gateway_public_key"
                and isinstance(old_val, str)
                and looks_like_secret_value(old_val)
                else old_val
            )
            audit_new = (
                f"wg-public:{fallback_val}"
                if key == "access_gateway_public_key"
                and isinstance(fallback_val, str)
                and looks_like_secret_value(fallback_val)
                else fallback_val
            )
            audit = SqliteAuditStore(data_dir / "audit.db")
            try:
                ids = RandomIdFactory()
                audit.emit(
                    AuditEvent.new(
                        clock=SystemClock(),
                        ids=ids,
                        actor="cli-operator",
                        action="settings.reset",
                        subject_type="setting",
                        subject_id=key,
                        tenant=None,
                        correlation_id=ids.new_id(IdPrefix.CORRELATION),
                        outcome=AuditOutcome.SUCCESS,
                        details={
                            "key": key,
                            "old_value": audit_old,
                            "new_value": audit_new,
                            "had_stored_value": had_stored,
                            "revision": new_rev,
                            "via": "cli",
                        },
                    )
                )
            finally:
                audit.close()

    ctx.emit(
        {
            "key": key,
            "unset": True,
            "had_stored_value": had_stored,
            "revision": new_rev,
            "effective_value": fallback_val,
        }
    )
    ctx.note(f"unset {key} (had_stored_value={str(had_stored).lower()})")
    return EXIT_OK


# ----------------------------------------------------------------------------------- serve


def cmd_serve(args: argparse.Namespace, ctx: Context) -> int:
    """Run the API: ``uvicorn "cyberrange.api:create_app" --factory``."""
    import uvicorn

    ctx.note(
        f"serving cyberrange.api:create_app on {args.host}:{args.port} "
        f"(identity: {ctx.environ.get('CYBERRANGE_IDENTITY', 'none')})"
    )
    uvicorn.run(
        "cyberrange.api:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        log_level=args.log_level,
    )
    return EXIT_OK


# ----------------------------------------------------------------------------------- parser


def _add_deployment_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--data-dir", help="sqlite/evidence directory of the deployment to inspect")
    sub.add_argument("--storage", choices=("memory", "sqlite"), help="override CYBERRANGE_STORAGE")
    sub.add_argument("--inventory", help="inventory YAML (default: CYBERRANGE_INVENTORY_FILE)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cyberrange",
        description="Cyber range operator CLI. Output is JSON on stdout; "
        "exit 0 ok, 1 problem found, 2 usage or unreadable input.",
    )
    parser.add_argument("--version", action="version", version=f"cyberrange {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, help_: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=help_, description=help_)

    p = add("validate", "validate a topology document (YAML or JSON)")
    p.add_argument("file")
    p.set_defaults(handler=cmd_validate)

    p = add("diff", "graph diff between two topology documents")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--exit-code", action="store_true", help="exit 1 when they differ")
    p.set_defaults(handler=cmd_diff)

    template = add("template", "list or instantiate catalog templates")
    tsub = template.add_subparsers(dest="template_command", required=True, metavar="ACTION")
    p = tsub.add_parser("list", help="list the shipped templates")
    p.set_defaults(handler=cmd_template_list)
    p = tsub.add_parser("instantiate", help="expand a template into a topology document")
    p.add_argument("name")
    p.add_argument("--var", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--tenant", default=SCENARIO_TENANT)
    p.add_argument("--topology-name", help="name for the topology (default: the template's)")
    p.add_argument("-o", "--output", help="write the YAML here instead of stdout")
    p.set_defaults(handler=cmd_template_instantiate)

    p = add("compile", "compile a topology to an execution plan (dry run; nothing provisioned)")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="accepted for clarity: always a dry run")
    p.add_argument("--inventory", help="inventory YAML (default: the shipped mock site)")
    p.add_argument("--hours", type=int, default=4, help="reservation length in hours")
    p.set_defaults(handler=cmd_compile)

    scenario = add("scenario", "run a full simulated scenario")
    ssub = scenario.add_subparsers(dest="scenario_command", required=True, metavar="ACTION")
    p = ssub.add_parser("run", help="template -> provision -> run -> evidence -> teardown")
    p.add_argument("--template", default="inline-dut")
    p.add_argument("--var", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--test-case", default="tcs_ipsBaselineHttp")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--start", help="simulation start (ISO-8601 with timezone)")
    p.add_argument("--inventory", help="inventory YAML (default: the shipped mock site)")
    p.add_argument("--out", required=True, help="directory for the evidence package and archive")
    p.set_defaults(handler=cmd_scenario_run)

    p = add("verify", "verify an evidence package (directory or zip)")
    p.add_argument("path")
    p.set_defaults(handler=cmd_verify)

    p = add("health", "daily health check of the configured deployment")
    _add_deployment_flags(p)
    p.set_defaults(handler=cmd_health)

    p = add("reconcile", "orphan reconciliation report (read-only; never deletes)")
    _add_deployment_flags(p)
    p.set_defaults(handler=cmd_reconcile)

    settings_cmd = add("settings", "inspect or recover persisted platform settings (offline)")
    stsub = settings_cmd.add_subparsers(dest="settings_command", required=True, metavar="ACTION")
    p = stsub.add_parser("list", help="list platform settings with effective values and sources")
    p.add_argument("--page", help="filter by exact Settings page title")
    p.add_argument(
        "--apply",
        choices=("live", "restart", "deployment"),
        help="filter by apply class",
    )
    p.add_argument(
        "--source",
        choices=("default", "environment", "settings"),
        help="filter by effective source",
    )
    _add_deployment_flags(p)
    p.set_defaults(handler=cmd_settings_list)

    p = stsub.add_parser("get", help="show one platform setting by key")
    p.add_argument("key")
    _add_deployment_flags(p)
    p.set_defaults(handler=cmd_settings_get)

    p = stsub.add_parser(
        "unset",
        help="remove a stored setting override (recovers bad stored values)",
    )
    p.add_argument("key")
    _add_deployment_flags(p)
    p.set_defaults(handler=cmd_settings_unset)

    p = add("serve", "run the API with uvicorn")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--log-level", default="info")
    p.set_defaults(handler=cmd_serve)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
    services_factory: ServicesFactory | None = None,
) -> int:
    """Entry point (``cyberrange = cyberrange.cli:main``). Returns the exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    ctx = Context(
        stdout=stdout or sys.stdout,
        stderr=stderr or sys.stderr,
        environ=dict(os.environ if environ is None else environ),
        services_factory=services_factory or _default_services,
    )
    try:
        return int(args.handler(args, ctx))
    except CliUsageError as exc:
        ctx.note(f"error: {exc}")
        return EXIT_USAGE
    except CyberRangeError as exc:
        ctx.emit({"ok": False, "error": exc.to_dict()})
        ctx.note(f"error [{exc.code}]: {exc.message}")
        return EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
