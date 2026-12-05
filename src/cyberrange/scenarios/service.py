"""The scenario service (task T47; plan §4.1; decision D15).

A scenario wraps T04's revision history. Its content lives in revisions of one lineage
(a draft while being edited, immutable once approved); the service adds the title, tags,
owner, tenant and project, status, sharing, optimistic concurrency, the canvas layout kept
outside the topology hash, duplicate / transfer / archive / delete, and export / import as one
package. Approval is T04's (``RevisionService.approve``), driven by the permission the API
layer checks (T41); the service never approves anything itself.

Safety properties
    * **Tenant scope on every read path** (invariant 16): a scenario of another tenant, or one
      the caller has no right to, is the same ``scenario_not_found`` as one that does not
      exist, on get, list, search, export and every write. A caller who can see a scenario
      but lacks the right for an operation gets ``scenario_right_required`` (403).
    * **Approved revisions are immutable**: editing an approved scenario starts a new draft
      revision of the same lineage; the approved one is never touched.
    * **No IaC in scenarios** (invariant 10): content is validated through T44, so nodes
      reference definitions by ID, version and digest and carry parameter values only.
    * **Untrusted documents** (invariant 14): node, link, byte and layout limits are checked
      before parsing or storing, imports are size-limited before YAML is read, and nothing a
      document names is fetched.
    * **Validation budget**: the total worst-case cost of the parameter patterns validation
      would evaluate is estimated first and bounded (:mod:`~cyberrange.scenarios.budget`).
    * Every state change emits an audit event carrying the actor and the scenario ID, and a
      refused attempt emits a failure event with the stable reason code. Events carry hashes,
      counts and status, never parameter or secret values.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    CanvasLayout,
    Clock,
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PolicyDeniedError,
    Principal,
    Topology,
)
from cyberrange.scenarios.budget import VALIDATION_BUDGET, check_validation_budget
from cyberrange.scenarios.errors import (
    ScenarioInUseError,
    ScenarioInvalidError,
    ScenarioNotFoundError,
    ScenarioStateError,
    ScenarioTooLargeError,
    ScenarioVersionConflictError,
)
from cyberrange.scenarios.lookups import (
    InstanceLookup,
    LibraryLookup,
    MemberDirectory,
    NoInstances,
    TemplateSource,
)
from cyberrange.scenarios.models import (
    Audience,
    Origin,
    Right,
    Scenario,
    ScenarioStatus,
    Sharing,
)
from cyberrange.scenarios.package import PackageDocument, build_package, read_package
from cyberrange.scenarios.store import ScenarioStore
from cyberrange.topology import (
    DefinitionSource,
    RevisionService,
    TopologyDiff,
    TopologyRevision,
    ValidationReport,
)

SUBJECT = "scenario"

MAX_NODES = 500
MAX_LINKS = 2000
MAX_DOCUMENT_BYTES = 1024 * 1024
"""A topology document in a request, as compact JSON, before it is parsed."""
MAX_LAYOUT_BYTES = 256 * 1024
MAX_NOTES = 200
MAX_LISTED_INSTANCES = 20

_BUILTIN_ADMINISTRATORS = frozenset({"tenant_admin", "platform_admin"})


@dataclass(frozen=True)
class Caller:
    """Who is acting: identity, tenant and projects from the request's principal.

    ``administrator`` is true for the built-in tenant and platform administrator roles (never
    a custom role): such a caller reaches every scenario of its own tenant.
    """

    id: str
    tenant: str
    projects: tuple[str, ...] = ()
    administrator: bool = False

    @classmethod
    def of(cls, principal: Any) -> Caller:
        """A caller from a ``cyberrange.domain.Principal``."""
        return cls(
            id=principal.id,
            tenant=principal.tenant,
            projects=tuple(principal.projects),
            administrator=bool(_BUILTIN_ADMINISTRATORS & set(principal.roles)),
        )


@dataclass(frozen=True)
class ScenarioEntry:
    """A scenario with the right the caller holds on it."""

    scenario: Scenario
    right: Right


@dataclass(frozen=True)
class ScenarioDetail:
    scenario: Scenario
    right: Right
    draft: TopologyRevision | None
    latest_approved: TopologyRevision | None


class ScenarioService:
    def __init__(
        self,
        *,
        store: ScenarioStore,
        revisions: RevisionService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        instances: InstanceLookup | None = None,
        definitions: DefinitionSource | None = None,
        templates: TemplateSource | None = None,
        library: LibraryLookup | None = None,
        validation_budget: int = VALIDATION_BUDGET,
    ) -> None:
        self._store = store
        self._revisions = revisions
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._instances: InstanceLookup = instances or NoInstances()
        self._definitions = definitions
        self._templates = templates
        self._library = library
        self._budget = validation_budget
        self._lock = threading.RLock()

    # ================================================================== access

    @staticmethod
    def right(caller: Caller, scenario: Scenario) -> Right | None:
        """The caller's effective right on a scenario, or ``None`` (not visible)."""
        if scenario.tenant != caller.tenant:
            return None
        if (
            scenario.project is not None
            and scenario.project not in caller.projects
            and not caller.administrator
        ):
            return None
        if caller.administrator or caller.id == scenario.owner:
            return Right.EDIT
        sharing = scenario.sharing
        if sharing.audience is Audience.TENANT:
            return sharing.right
        if sharing.audience is Audience.USERS and caller.id in sharing.users:
            return sharing.right
        return None

    def topology_access(
        self, caller: Caller, topology_ids: Iterable[str]
    ) -> dict[str, Right | bool | None]:
        """The caller's access to each lineage as the legacy topology routes see it:
        ``True`` when it belongs to no scenario (legacy behaviour), a ``Right`` when a live
        scenario owns it and the caller may view it, ``None`` when the caller must see nothing
        (a scenario they may not view; an orphaned lineage of a deleted scenario is visible to
        administrators only)."""
        owners = {s.topology_id: s for s in self._store.list(tenant=caller.tenant)}
        found: dict[str, Right | bool | None] = {}
        for topology_id in topology_ids:
            scenario = owners.get(topology_id)
            if scenario is not None:
                found[topology_id] = self.right(caller, scenario)
            elif self._store.retired(topology_id):
                found[topology_id] = Right.EDIT if caller.administrator else None
            else:
                found[topology_id] = True
        return found

    @staticmethod
    def can_manage(caller: Caller, scenario: Scenario) -> bool:
        """Owner or tenant administrator: may delete, transfer and change sharing."""
        return scenario.tenant == caller.tenant and (
            caller.administrator or caller.id == scenario.owner
        )

    def _correlation(self, correlation_id: str | None) -> str:
        return correlation_id or self._ids.new_id(IdPrefix.CORRELATION)

    def _emit(
        self,
        action: str,
        subject_id: str,
        caller: Caller,
        correlation_id: str,
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=caller.id,
                action=action,
                subject_type=SUBJECT,
                subject_id=subject_id,
                tenant=caller.tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )

    @contextmanager
    def _attempt(
        self, action: str, caller: Caller, subject_id: str, correlation_id: str
    ) -> Iterator[None]:
        """Audit a refused attempt (failure event with the stable reason) and re-raise."""
        try:
            yield
        except ScenarioNotFoundError:
            raise  # already answered uniformly; a probe is audited in ``_load``
        except CyberRangeError as exc:
            self._emit(
                action,
                subject_id,
                caller,
                correlation_id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": exc.code},
            )
            raise

    def _load(
        self, caller: Caller, scenario_id: str, need: Right, *, manage: bool = False
    ) -> Scenario:
        scenario = self._store.get(scenario_id)  # ScenarioNotFoundError
        held = self.right(caller, scenario)
        if held is None:
            self._emit(
                "scenario.access_denied",
                scenario_id[:200],
                caller,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={"reason": "not_visible"},
            )
            raise ScenarioNotFoundError("scenario not found", details={})
        if not held.covers(need) or (manage and not self.can_manage(caller, scenario)):
            self._emit(
                "scenario.access_denied",
                scenario_id,
                caller,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={
                    "reason": "right_required",
                    "required": "manage" if manage else need.value,
                },
            )
            raise PolicyDeniedError(
                "the caller's right on this scenario does not allow that",
                code="scenario_right_required",
                details={"required": "manage" if manage else need.value, "right": held.value},
            )
        return scenario

    # ================================================================== documents

    def _check_raw(self, document: Mapping[str, Any]) -> None:
        nodes, links = document.get("nodes"), document.get("links")
        if isinstance(nodes, list) and len(nodes) > MAX_NODES:
            raise ScenarioTooLargeError(
                f"a scenario has at most {MAX_NODES} nodes", details={"max_nodes": MAX_NODES}
            )
        if isinstance(links, list) and len(links) > MAX_LINKS:
            raise ScenarioTooLargeError(
                f"a scenario has at most {MAX_LINKS} links", details={"max_links": MAX_LINKS}
            )
        if _json_size(document) > MAX_DOCUMENT_BYTES:
            raise ScenarioTooLargeError(
                f"a topology document is at most {MAX_DOCUMENT_BYTES} bytes",
                code="document_too_large",
                details={"max_bytes": MAX_DOCUMENT_BYTES},
            )

    def _invalid(self, document: Mapping[str, Any], exc: DomainValidationError) -> CyberRangeError:
        report = self._revisions.validate_data(document)
        return DomainValidationError(
            "the topology document is invalid",
            code="topology_invalid",
            details={
                "diagnostics": [d.to_data() for d in report.diagnostics],
                "errors": exc.details.get("errors", []),
            },
        )

    def _parse(self, tenant: str, document: Topology | Mapping[str, Any]) -> Topology:
        """A topology for ``tenant`` from a document (never another tenant's) or a model."""
        if isinstance(document, Topology):
            if document.tenant != tenant:
                raise PolicyDeniedError(
                    "a scenario can only hold a topology of its own tenant", code="tenant_mismatch"
                )
            topology = document
        else:
            self._check_raw(document)
            data = dict(document)
            if data.get("tenant") is not None and data["tenant"] != tenant:
                raise PolicyDeniedError(
                    "a scenario can only hold a topology of its own tenant", code="tenant_mismatch"
                )
            data["tenant"] = tenant
            try:
                topology = Topology.parse(data)
            except DomainValidationError as exc:
                raise self._invalid(data, exc) from exc
        self._check_size(topology)
        return topology

    @staticmethod
    def _check_size(topology: Topology) -> None:
        if len(topology.nodes) > MAX_NODES or len(topology.links) > MAX_LINKS:
            raise ScenarioTooLargeError(
                "the scenario exceeds the node or link limit",
                details={"max_nodes": MAX_NODES, "max_links": MAX_LINKS},
            )

    def _layout(self, data: CanvasLayout | Mapping[str, Any], topology: Topology) -> CanvasLayout:
        """A strict layout: within the size limits and naming only nodes of ``topology``."""
        if isinstance(data, CanvasLayout):
            layout = data
        else:
            if _json_size(data) > MAX_LAYOUT_BYTES:
                raise ScenarioTooLargeError(
                    f"a layout document is at most {MAX_LAYOUT_BYTES} bytes",
                    code="layout_too_large",
                    details={"max_bytes": MAX_LAYOUT_BYTES},
                )
            layout = CanvasLayout.parse(data)
        if len(layout.notes) > MAX_NOTES:
            raise ScenarioTooLargeError(
                f"a layout has at most {MAX_NOTES} sticky notes",
                code="layout_too_large",
                details={"max_notes": MAX_NOTES},
            )
        known = {n.id for n in topology.nodes}
        unknown = sorted(set(layout.nodes) - known)
        if unknown:
            raise DomainValidationError(
                "the layout places nodes the scenario does not have",
                code="layout_invalid",
                details={
                    "errors": [
                        {
                            "loc": f"nodes.{name}",
                            "type": "unknown_layout_node",
                            "msg": "no such node",
                        }
                        for name in unknown[:20]
                    ]
                },
            )
        return layout

    @staticmethod
    def _pruned(layout: CanvasLayout, topology: Topology) -> CanvasLayout:
        known = {n.id for n in topology.nodes}
        if set(layout.nodes) <= known:
            return layout
        return layout.evolve(nodes={k: v for k, v in layout.nodes.items() if k in known})

    def _guard_cost(self, topology: Topology) -> None:
        check_validation_budget(topology, self._definitions, budget=self._budget)

    # ================================================================== reads

    def get(self, caller: Caller, scenario_id: str) -> ScenarioDetail:
        scenario = self._load(caller, scenario_id, Right.VIEW)
        right = self.right(caller, scenario)
        assert right is not None
        draft = (
            self._revisions.get(scenario.draft_revision_id) if scenario.draft_revision_id else None
        )
        approved = (
            self._revisions.get(scenario.latest_approved_revision_id)
            if scenario.latest_approved_revision_id
            else None
        )
        return ScenarioDetail(scenario, right, draft, approved)

    def list(
        self,
        caller: Caller,
        *,
        owner: str | None = None,
        status: ScenarioStatus | None = None,
        tag: str | None = None,
        project: str | None = None,
        include_archived: bool = False,
    ) -> tuple[ScenarioEntry, ...]:
        """The caller's tenant's scenarios the caller may view, filtered. Archived ones are
        left out unless ``status`` is archived or ``include_archived`` is set."""
        found: list[ScenarioEntry] = []
        for scenario in self._store.list(tenant=caller.tenant):
            right = self.right(caller, scenario)
            if right is None:
                continue
            if status is not None and scenario.status is not status:
                continue
            if status is None and scenario.archived and not include_archived:
                continue
            if owner is not None and scenario.owner != owner:
                continue
            if tag is not None and tag not in scenario.tags:
                continue
            if project is not None and scenario.project != project:
                continue
            found.append(ScenarioEntry(scenario, right))
        return tuple(found)

    def revisions(self, caller: Caller, scenario_id: str) -> tuple[TopologyRevision, ...]:
        scenario = self._load(caller, scenario_id, Right.VIEW)
        return self._revisions.list(topology_id=scenario.topology_id)

    def _revision_of(self, scenario: Scenario, revision_id: str) -> TopologyRevision:
        try:
            revision = self._revisions.get(revision_id)
        except NotFoundError:
            raise NotFoundError("revision not found", code="revision_not_found") from None
        if revision.topology_id != scenario.topology_id:
            raise NotFoundError("revision not found", code="revision_not_found")
        return revision

    def _current(self, scenario: Scenario) -> TopologyRevision:
        """The working content: the open draft, else the latest approved revision."""
        revision_id = scenario.draft_revision_id or scenario.latest_approved_revision_id
        assert revision_id is not None  # guaranteed by the model
        return self._revisions.get(revision_id)

    def validate(
        self, caller: Caller, scenario_id: str
    ) -> tuple[ValidationReport, TopologyRevision]:
        """Validate the working content again against today's approvals and definitions
        (read only)."""
        scenario = self._load(caller, scenario_id, Right.VIEW)
        revision = self._current(scenario)
        self._guard_cost(revision.topology)
        return self._revisions.validate(revision.topology), revision

    def diff(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        old: str | None = None,
        new: str | None = None,
    ) -> tuple[TopologyRevision, TopologyRevision, TopologyDiff]:
        """Graph diff between two revisions of the scenario. ``new`` defaults to the working
        content and ``old`` to the latest approved revision (or the one before ``new``)."""
        scenario = self._load(caller, scenario_id, Right.VIEW)
        new_rev = self._revision_of(scenario, new) if new else self._current(scenario)
        if old:
            old_rev = self._revision_of(scenario, old)
        else:
            approved = [
                r
                for r in self._revisions.list(topology_id=scenario.topology_id)
                if r.is_approved and r.id != new_rev.id
            ]
            if not approved:
                raise DomainValidationError(
                    "there is no earlier approved revision to compare with",
                    code="diff_baseline_missing",
                )
            old_rev = max(approved, key=lambda r: r.number or 0)
        return old_rev, new_rev, self._revisions.diff(old_rev.id, new_rev.id)

    def approved_revision(
        self, caller: Caller, scenario_id: str, revision_id: str | None = None
    ) -> TopologyRevision:
        """The approved revision an instance may be launched from (needs the *use* right):
        the latest approved one, or ``revision_id`` if it is an approved revision of this
        scenario. Draft content is never returned."""
        scenario = self._load(caller, scenario_id, Right.USE)
        if scenario.archived:
            raise ScenarioStateError("the scenario is archived", code="scenario_archived")
        if revision_id is not None:
            revision = self._revision_of(scenario, revision_id)
            if not revision.is_approved:
                raise ScenarioStateError(
                    "that revision is not approved", code="revision_not_approved"
                )
            return revision
        if scenario.latest_approved_revision_id is None:
            raise ScenarioStateError(
                "the scenario has no approved revision", code="scenario_not_approved"
            )
        return self._revisions.get(scenario.latest_approved_revision_id)

    # ================================================================== creation

    def _project_ok(self, caller: Caller, project: str | None) -> None:
        if project is not None and project not in caller.projects and not caller.administrator:
            raise PolicyDeniedError(
                "the caller is not a member of that project", code="not_project_member"
            )

    def _create(
        self,
        caller: Caller,
        *,
        action: str,
        title: str,
        summary: str,
        tags: tuple[str, ...],
        project: str | None,
        topology: Topology,
        layout: CanvasLayout,
        origin: Origin | None,
        sharing: Sharing | None,
        correlation_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> Scenario:
        with self._lock, self._attempt(action, caller, "new", correlation_id):
            self._project_ok(caller, project)
            self._guard_cost(topology)
            layout = self._layout(self._pruned(layout, topology), topology)
            stored = topology.without_layout()
            revision = self._revisions.submit(
                stored, actor=caller.id, comment="", correlation_id=correlation_id
            )
            now = self._clock.now()
            try:
                scenario = Scenario.parse(
                    {
                        "id": self._ids.new_id(IdPrefix.SCENARIO),
                        "tenant": caller.tenant,
                        "project": project,
                        "owner": caller.id,
                        "created_by": caller.id,
                        "created_at": now,
                        "updated_at": now,
                        "title": title,
                        "summary": summary,
                        "tags": tags,
                        "topology_id": revision.topology_id,
                        "draft_revision_id": revision.id,
                        "layout": layout,
                        "layout_version": 1 if (layout.nodes or layout.notes or layout.view) else 0,
                        "sharing": sharing or Sharing(),
                        "origin": origin,
                    }
                )
                self._store.add(scenario)
            except BaseException:
                self._revisions.delete_draft(
                    revision.id, actor=caller.id, correlation_id=correlation_id
                )
                raise
            self._emit(
                action,
                scenario.id,
                caller,
                correlation_id,
                details={
                    "topology_id": scenario.topology_id,
                    "revision_id": revision.id,
                    "content_hash": revision.content_hash,
                    "nodes": len(stored.nodes),
                    "errors": len(revision.validation.errors) if revision.validation else 0,
                    "version": scenario.version,
                    **(details or {}),
                },
            )
            return scenario

    def create_blank(
        self,
        caller: Caller,
        *,
        title: str,
        summary: str = "",
        tags: tuple[str, ...] = (),
        project: str | None = None,
        sharing: Sharing | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """A new scenario with an empty canvas (a draft with no nodes)."""
        cid = self._correlation(correlation_id)
        try:
            topology = Topology.parse(
                {"name": title.strip()[:200] or "-", "tenant": caller.tenant, "nodes": []}
            )
        except DomainValidationError as exc:
            raise DomainValidationError(
                "the title is not valid",
                code="scenario_invalid",
                details={"errors": exc.details.get("errors", [])},
            ) from exc
        return self._create(
            caller,
            action="scenario.create",
            title=title,
            summary=summary,
            tags=tags,
            project=project,
            topology=topology,
            layout=CanvasLayout(),
            origin=None,
            sharing=sharing,
            correlation_id=cid,
            details={"source": "blank"},
        )

    def create_from_document(
        self,
        caller: Caller,
        *,
        title: str,
        document: Mapping[str, Any],
        layout: Mapping[str, Any] | None = None,
        summary: str = "",
        tags: tuple[str, ...] = (),
        project: str | None = None,
        sharing: Sharing | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """A new scenario from a topology document (its embedded layout is kept as the
        scenario's layout unless ``layout`` is given)."""
        cid = self._correlation(correlation_id)
        with self._attempt("scenario.create", caller, "new", cid):
            topology = self._parse(caller.tenant, document)
            chosen = self._layout(layout, topology) if layout is not None else topology.layout
        return self._create(
            caller,
            action="scenario.create",
            title=title,
            summary=summary,
            tags=tags,
            project=project,
            topology=topology,
            layout=chosen,
            origin=None,
            sharing=sharing,
            correlation_id=cid,
            details={"source": "document"},
        )

    def create_from_template(
        self,
        caller: Caller,
        *,
        template_id: str,
        variables: Mapping[str, Any] | None = None,
        title: str | None = None,
        summary: str = "",
        tags: tuple[str, ...] = (),
        project: str | None = None,
        sharing: Sharing | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """A new scenario from a topology template."""
        cid = self._correlation(correlation_id)
        with self._attempt("scenario.create", caller, "new", cid):
            if self._templates is None:
                raise ConflictError(
                    "no template source is configured", code="templates_unavailable"
                )
            topology = self._parse(
                caller.tenant,
                self._templates.instantiate(
                    template_id, variables, tenant=caller.tenant, name=title
                ),
            )
        return self._create(
            caller,
            action="scenario.create",
            title=title or topology.name,
            summary=summary,
            tags=tags,
            project=project,
            topology=topology,
            layout=topology.layout,
            origin=Origin(kind="template", id=template_id, topology_hash=topology.compute_hash()),
            sharing=sharing,
            correlation_id=cid,
            details={"source": "template", "template": template_id},
        )

    def create_from_library(
        self,
        caller: Caller,
        *,
        principal: Principal,
        entry_id: str,
        title: str | None = None,
        project: str | None = None,
        sharing: Sharing | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """A new scenario as an independent copy of a library entry's snapshot (T55); the
        entry is recorded as the origin. ``principal`` is the caller's identity with its roles:
        the library checks its permission to view as well as the entry's audience."""
        cid = self._correlation(correlation_id)
        with self._attempt("scenario.create", caller, "new", cid):
            if self._library is None:
                raise ConflictError("no library is configured", code="library_unavailable")
            snapshot = self._library.snapshot(entry_id, principal=principal)
            topology = snapshot.topology
            if topology.tenant != caller.tenant:
                topology = topology.evolve(tenant=caller.tenant)
            topology = self._parse(caller.tenant, topology)
        return self._create(
            caller,
            action="scenario.create",
            title=title or snapshot.title,
            summary=snapshot.summary,
            tags=snapshot.tags,
            project=project,
            topology=topology,
            layout=snapshot.layout,
            origin=Origin(
                kind="library_entry", id=snapshot.entry_id, topology_hash=topology.compute_hash()
            ),
            sharing=sharing,
            correlation_id=cid,
            details={"source": "library", "entry": snapshot.entry_id},
        )

    def duplicate(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        title: str | None = None,
        project: str | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """An independent copy (needs the *use* right): a new identity, the same topology
        hash, the layout and metadata, private to the caller, with the source recorded as its
        origin. Copies the working content (open draft, else latest approved revision)."""
        cid = self._correlation(correlation_id)
        source = self._load(caller, scenario_id, Right.USE)
        revision = self._current(source)
        copy = self._create(
            caller,
            action="scenario.duplicate",
            title=title or f"Copy of {source.title}"[:200],
            summary=source.summary,
            tags=source.tags,
            project=project,
            topology=revision.topology,
            layout=source.layout,
            origin=Origin(kind="scenario", id=source.id, topology_hash=revision.content_hash),
            sharing=Sharing(audience=Audience.PRIVATE),
            correlation_id=cid,
            details={"source_scenario_id": source.id},
        )
        return copy

    # ------------------------------------------------------------ export / import

    def export_package(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        revision_id: str | None = None,
        correlation_id: str | None = None,
    ) -> str:
        """The scenario as one YAML package: topology, layout, metadata. Defaults to the
        working content; ``revision_id`` names another revision of the scenario."""
        cid = self._correlation(correlation_id)
        scenario = self._load(caller, scenario_id, Right.VIEW)
        revision = (
            self._revision_of(scenario, revision_id) if revision_id else self._current(scenario)
        )
        text = build_package(
            scenario, revision.topology, scenario.layout, revision_number=revision.number
        )
        self._emit(
            "scenario.export",
            scenario.id,
            caller,
            cid,
            details={"revision_id": revision.id, "content_hash": revision.content_hash},
        )
        return text

    def import_package(
        self,
        caller: Caller,
        text: str,
        *,
        title: str | None = None,
        project: str | None = None,
        sharing: Sharing | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """A new draft scenario from a package. Refused with diagnostics when the document is
        oversize, malformed, edited (hash mismatch), holds a secret-like value, or pins a
        node definition that does not exist."""
        cid = self._correlation(correlation_id)
        with self._attempt("scenario.import", caller, "new", cid):
            try:
                package: PackageDocument = read_package(text)
            except DomainValidationError as exc:
                raise _import_error(exc) from exc
            self._check_raw(package.topology)
            try:
                topology = Topology.parse(package.topology)
            except DomainValidationError as exc:
                report = self._revisions.validate_data(package.topology)
                raise DomainValidationError(
                    "the package's topology is invalid",
                    code="scenario_import_invalid",
                    details={
                        "diagnostics": [d.to_data() for d in report.diagnostics],
                        "errors": exc.details.get("errors", []),
                    },
                ) from exc
            if topology.compute_hash() != package.metadata.topology_hash:
                raise DomainValidationError(
                    "the package was edited: its topology does not match the recorded hash",
                    code="package_hash_mismatch",
                )
            if topology.tenant != caller.tenant:
                topology = topology.evolve(tenant=caller.tenant)
            self._check_size(topology)
            self._guard_cost(topology)
            report = self._revisions.validate(topology)
            unknown = report.with_code("definition_unknown")
            if unknown:
                raise DomainValidationError(
                    "the package pins node definitions that are not available here",
                    code="scenario_import_invalid",
                    details={"diagnostics": [d.to_data() for d in unknown]},
                )
            try:
                layout = self._layout(package.layout, topology)
            except DomainValidationError as exc:
                raise _import_error(exc) from exc
        return self._create(
            caller,
            action="scenario.import",
            title=title or package.metadata.title,
            summary=package.metadata.summary,
            tags=package.metadata.tags,
            project=project,
            topology=topology,
            layout=layout,
            origin=Origin(kind="import", topology_hash=topology.compute_hash()),
            sharing=sharing,
            correlation_id=cid,
            details={"source": "import", "package_hash": package.metadata.topology_hash},
        )

    # ================================================================== changes

    def _bump(self, scenario: Scenario, **changes: Any) -> Scenario:
        return scenario.evolve(
            version=scenario.version + 1, updated_at=self._clock.now(), **changes
        )

    def _save(self, before: Scenario, after: Scenario) -> None:
        self._store.update(after, expected=(before.version, before.layout_version))

    @staticmethod
    def _expect(scenario: Scenario, expected_version: int | None) -> None:
        if expected_version is not None and expected_version != scenario.version:
            raise ScenarioVersionConflictError(
                f"the scenario is at version {scenario.version}, not {expected_version}",
                details={
                    "scenario_id": scenario.id,
                    "current_version": scenario.version,
                    "expected_version": expected_version,
                },
            )

    @staticmethod
    def _active(scenario: Scenario) -> None:
        if scenario.archived:
            raise ScenarioStateError("the scenario is archived", code="scenario_archived")

    def update_details(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        title: str | None = None,
        summary: str | None = None,
        tags: tuple[str, ...] | None = None,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """Rename, retag or re-describe. Never touches revisions or the topology hash."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.update", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            self._expect(scenario, expected_version)
            changes: dict[str, Any] = {}
            if title is not None:
                changes["title"] = title
            if summary is not None:
                changes["summary"] = summary
            if tags is not None:
                changes["tags"] = tags
            updated = self._bump(scenario, **changes)
            self._save(scenario, updated)
            self._emit(
                "scenario.update",
                scenario.id,
                caller,
                cid,
                details={"fields": sorted(changes), "version": updated.version},
            )
            return updated

    def save_draft(
        self,
        caller: Caller,
        scenario_id: str,
        document: Topology | Mapping[str, Any],
        *,
        expected_version: int,
        layout: Mapping[str, Any] | CanvasLayout | None = None,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> Scenario:
        """Replace the working draft. ``expected_version`` must be the scenario's current
        version, otherwise ``version_conflict`` names the live one. On an approved scenario
        this starts a new draft revision of the same lineage (the approved revision is never
        touched). A layout inside the document is moved to the scenario's layout; layout
        entries of nodes that no longer exist are dropped."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.save_draft", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            if scenario.status is ScenarioStatus.IN_REVIEW:
                raise ScenarioStateError(
                    "the draft is in review and cannot be changed; withdraw it first",
                    code="scenario_in_review",
                )
            self._expect(scenario, expected_version)
            topology = self._parse(scenario.tenant, document)
            self._guard_cost(topology)
            if layout is not None:
                new_layout = self._layout(layout, topology)
            elif topology.layout.nodes or topology.layout.notes or topology.layout.view:
                new_layout = self._layout(topology.layout, topology)
            else:
                new_layout = self._pruned(scenario.layout, topology)
            stored = topology.without_layout()
            if scenario.draft_revision_id is not None:
                revision = self._revisions.update_draft(
                    scenario.draft_revision_id, stored, actor=caller.id, correlation_id=cid
                )
            else:
                revision = self._revisions.submit(
                    stored,
                    actor=caller.id,
                    topology_id=scenario.topology_id,
                    parent_revision_id=scenario.latest_approved_revision_id,
                    comment=comment,
                    correlation_id=cid,
                )
            layout_changed = new_layout != scenario.layout
            updated = self._bump(
                scenario,
                status=ScenarioStatus.DRAFT,
                draft_revision_id=revision.id,
                layout=new_layout,
                layout_version=scenario.layout_version + (1 if layout_changed else 0),
            )
            self._save(scenario, updated)
            self._emit(
                "scenario.save_draft",
                scenario.id,
                caller,
                cid,
                details={
                    "revision_id": revision.id,
                    "content_hash": revision.content_hash,
                    "errors": len(revision.validation.errors) if revision.validation else 0,
                    "version": updated.version,
                },
            )
            return updated

    def save_layout(
        self,
        caller: Caller,
        scenario_id: str,
        layout: Mapping[str, Any] | CanvasLayout,
        *,
        expected_layout_version: int | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """Save positions, sticky notes and viewport. The layout is stored on the scenario,
        outside every revision, so no topology hash can change (it is also allowed while the
        scenario is approved or in review). The layout must name only nodes of the working
        content."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.save_layout", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            if (
                expected_layout_version is not None
                and expected_layout_version != scenario.layout_version
            ):
                raise ScenarioVersionConflictError(
                    f"the layout is at version {scenario.layout_version}, "
                    f"not {expected_layout_version}",
                    details={
                        "scenario_id": scenario.id,
                        "current_layout_version": scenario.layout_version,
                        "expected_layout_version": expected_layout_version,
                    },
                )
            checked = self._layout(layout, self._current(scenario).topology)
            updated = scenario.evolve(
                layout=checked,
                layout_version=scenario.layout_version + 1,
                updated_at=self._clock.now(),
            )
            self._save(scenario, updated)
            self._emit(
                "scenario.save_layout",
                scenario.id,
                caller,
                cid,
                details={"layout_version": updated.layout_version},
            )
            return updated

    def submit(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> Scenario:
        """Submit the working draft for review. A scenario with error diagnostics cannot be
        submitted (``scenario_has_errors`` carries them)."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.submit", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            if scenario.status is not ScenarioStatus.DRAFT:
                raise ScenarioStateError(
                    f"only a draft can be submitted, not {scenario.status.value}",
                    code="scenario_state",
                    details={"status": scenario.status.value},
                )
            revision = self._current(scenario)
            self._guard_cost(revision.topology)
            report = self._revisions.validate(revision.topology)
            if report.has_errors:
                raise ScenarioInvalidError(
                    f"scenario {scenario.id} has {len(report.errors)} validation error(s) "
                    "and cannot be submitted",
                    details={"diagnostics": [d.to_data() for d in report.errors]},
                )
            updated = self._bump(scenario, status=ScenarioStatus.IN_REVIEW)
            self._save(scenario, updated)
            self._emit(
                "scenario.submit",
                scenario.id,
                caller,
                cid,
                details={
                    "revision_id": revision.id,
                    "content_hash": revision.content_hash,
                    "warnings": len(report.warnings),
                    "comment_given": bool(comment),
                    "version": updated.version,
                },
            )
            return updated

    def withdraw(
        self, caller: Caller, scenario_id: str, *, correlation_id: str | None = None
    ) -> Scenario:
        """Take a submitted draft back to editing."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.withdraw", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            if scenario.status is not ScenarioStatus.IN_REVIEW:
                raise ScenarioStateError(
                    "only a scenario in review can be withdrawn",
                    details={"status": scenario.status.value},
                )
            updated = self._bump(scenario, status=ScenarioStatus.DRAFT)
            self._save(scenario, updated)
            self._emit(
                "scenario.withdraw", scenario.id, caller, cid, details={"version": updated.version}
            )
            return updated

    def approve(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> Scenario:
        """Freeze the submitted draft as the next approved revision (T04's ``approve``, which
        validates again). The caller's permission to approve (T41) is checked by the API
        layer; the service requires a scenario in review and the right to view it."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.approve", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.VIEW)
            self._active(scenario)
            if scenario.status is not ScenarioStatus.IN_REVIEW:
                raise ScenarioStateError(
                    "only a scenario in review can be approved",
                    details={"status": scenario.status.value},
                )
            assert scenario.draft_revision_id is not None
            self._guard_cost(self._revisions.get(scenario.draft_revision_id).topology)
            try:
                approved = self._revisions.approve(
                    scenario.draft_revision_id, actor=caller.id, comment=comment, correlation_id=cid
                )
            except DomainValidationError as exc:
                if exc.code != "revision_has_errors":
                    raise
                raise ScenarioInvalidError(
                    f"scenario {scenario.id} has validation errors and cannot be approved",
                    details={"diagnostics": exc.details.get("diagnostics", [])},
                ) from exc
            except ConflictError as exc:
                raise ScenarioStateError(
                    "the working draft was changed or decided outside the scenario",
                    code="scenario_out_of_sync",
                    details={"reason": exc.code},
                ) from exc
            updated = self._bump(
                scenario,
                status=ScenarioStatus.APPROVED,
                draft_revision_id=None,
                latest_approved_revision_id=approved.id,
            )
            self._save(scenario, updated)
            self._emit(
                "scenario.approve",
                scenario.id,
                caller,
                cid,
                details={
                    "revision_id": approved.id,
                    "number": approved.number,
                    "content_hash": approved.content_hash,
                    "version": updated.version,
                },
            )
            return updated

    def reject(
        self,
        caller: Caller,
        scenario_id: str,
        *,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> Scenario:
        """Refuse the submitted draft: it is recorded as a rejected (immutable) revision and
        the scenario returns to ``draft`` with a new draft of the same content."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.reject", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.VIEW)
            self._active(scenario)
            if scenario.status is not ScenarioStatus.IN_REVIEW:
                raise ScenarioStateError(
                    "only a scenario in review can be rejected",
                    details={"status": scenario.status.value},
                )
            assert scenario.draft_revision_id is not None
            try:
                rejected = self._revisions.reject(
                    scenario.draft_revision_id, actor=caller.id, comment=comment, correlation_id=cid
                )
            except ConflictError as exc:
                raise ScenarioStateError(
                    "the working draft was changed or decided outside the scenario",
                    code="scenario_out_of_sync",
                    details={"reason": exc.code},
                ) from exc
            reopened = self._revisions.submit(
                rejected.topology,
                actor=caller.id,
                topology_id=scenario.topology_id,
                parent_revision_id=rejected.id,
                comment="reopened after rejection",
                correlation_id=cid,
            )
            updated = self._bump(
                scenario, status=ScenarioStatus.DRAFT, draft_revision_id=reopened.id
            )
            self._save(scenario, updated)
            self._emit(
                "scenario.reject",
                scenario.id,
                caller,
                cid,
                details={
                    "rejected_revision_id": rejected.id,
                    "revision_id": reopened.id,
                    "version": updated.version,
                },
            )
            return updated

    def transfer_owner(
        self,
        caller: Caller,
        scenario_id: str,
        new_owner: str,
        *,
        members: MemberDirectory,
        correlation_id: str | None = None,
    ) -> Scenario:
        """Hand the scenario to another member of its tenant (owner or administrator)."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.transfer", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT, manage=True)
            self._active(scenario)
            if new_owner == scenario.owner:
                raise ScenarioStateError(
                    "that user already owns the scenario", code="owner_unchanged"
                )
            if not members.is_member(new_owner, scenario.tenant):
                raise DomainValidationError(
                    "the new owner is not an active member of the scenario's tenant",
                    code="owner_not_member",
                )
            updated = self._bump(scenario, owner=new_owner)
            self._save(scenario, updated)
            self._emit(
                "scenario.transfer",
                scenario.id,
                caller,
                cid,
                details={"from_owner": scenario.owner, "to_owner": new_owner},
            )
            return updated

    def set_sharing(
        self,
        caller: Caller,
        scenario_id: str,
        sharing: Sharing,
        *,
        members: MemberDirectory | None = None,
        correlation_id: str | None = None,
    ) -> Scenario:
        """Change who may view, use or edit (owner or administrator). Every named user must
        be an active member of the scenario's tenant; an unknown user and a user of another
        tenant are refused with the same error. Naming users without a member directory is
        refused (fail closed)."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.share", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT, manage=True)
            self._active(scenario)
            if sharing.users and (
                members is None
                or not all(members.is_member(u, scenario.tenant) for u in sharing.users)
            ):
                raise DomainValidationError(
                    "every named user must be an active member of the scenario's tenant",
                    code="sharing_user_not_member",
                )
            updated = self._bump(scenario, sharing=sharing)
            self._save(scenario, updated)
            self._emit(
                "scenario.share",
                scenario.id,
                caller,
                cid,
                details={
                    "audience": sharing.audience.value,
                    "right": sharing.right.value,
                    "users": len(sharing.users),
                    "version": updated.version,
                },
            )
            return updated

    def archive(
        self, caller: Caller, scenario_id: str, *, correlation_id: str | None = None
    ) -> Scenario:
        """Hide from default lists. Revisions, layout and the audit trail are kept."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.archive", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            self._active(scenario)
            updated = self._bump(
                scenario, status=ScenarioStatus.ARCHIVED, restore_status=scenario.status
            )
            self._save(scenario, updated)
            self._emit(
                "scenario.archive",
                scenario.id,
                caller,
                cid,
                details={"was": scenario.status.value, "version": updated.version},
            )
            return updated

    def restore(
        self, caller: Caller, scenario_id: str, *, correlation_id: str | None = None
    ) -> Scenario:
        """Bring an archived scenario back to the status it had."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.restore", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT)
            if not scenario.archived:
                raise ScenarioStateError(
                    "the scenario is not archived", code="scenario_not_archived"
                )
            assert scenario.restore_status is not None
            updated = self._bump(scenario, status=scenario.restore_status, restore_status=None)
            self._save(scenario, updated)
            self._emit(
                "scenario.restore",
                scenario.id,
                caller,
                cid,
                details={"status": updated.status.value, "version": updated.version},
            )
            return updated

    def delete(
        self, caller: Caller, scenario_id: str, *, correlation_id: str | None = None
    ) -> None:
        """Delete the scenario (owner or administrator). Refused while any of its instances
        is not archived. The open draft is removed; approved revisions are immutable and stay
        in the revision store, and the audit trail is never touched."""
        cid = self._correlation(correlation_id)
        with self._lock, self._attempt("scenario.delete", caller, scenario_id, cid):
            scenario = self._load(caller, scenario_id, Right.EDIT, manage=True)
            blocking = self._instances.unarchived(scenario.id, tenant=scenario.tenant)
            if blocking:
                raise ScenarioInUseError(
                    f"{len(blocking)} instance(s) of the scenario are not archived",
                    details={
                        "count": len(blocking),
                        "instances": [
                            {"id": i.id, "state": i.state} for i in blocking[:MAX_LISTED_INSTANCES]
                        ],
                    },
                )
            self._store.delete(scenario.id)
            if scenario.draft_revision_id is not None:
                with contextlib.suppress(NotFoundError):  # already gone: nothing to remove
                    self._revisions.delete_draft(
                        scenario.draft_revision_id, actor=caller.id, correlation_id=cid
                    )
            self._emit(
                "scenario.delete",
                scenario.id,
                caller,
                cid,
                details={"topology_id": scenario.topology_id, "status": scenario.status.value},
            )


def _json_size(value: Any) -> int:
    """The compact JSON size of a request document (bounded before it is parsed further)."""
    try:
        return len(json.dumps(value, separators=(",", ":"), default=str))
    except (TypeError, ValueError, RecursionError):
        raise ScenarioTooLargeError(
            "the document cannot be measured", code="document_invalid"
        ) from None


def _import_error(exc: DomainValidationError) -> DomainValidationError:
    """Keep a size refusal's own code; every other package problem is one stable code."""
    if exc.code in {"document_too_large", "layout_too_large"}:
        return exc
    return DomainValidationError(
        "the package is not a valid scenario package",
        code="scenario_import_invalid",
        details={"errors": exc.details.get("errors", []), "reason": exc.code},
    )
