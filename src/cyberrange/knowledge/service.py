"""The knowledge center service (task T55; decisions D12, D15).

A library entry is a published, immutable snapshot of an approved scenario revision with reader
metadata, plus demo material: a Markdown script with version history, a demo video (external
link or upload) and attachments. See :mod:`cyberrange.knowledge.models`.

Safety properties
    * **Tenant and audience scope on every read path** (invariant 16): list, search, detail,
      versions, script, assets and downloads all go through one visibility rule. An entry the
      caller may not view, another tenant's, or an unpublished one of someone else is the same
      ``library_entry_not_found`` as one that does not exist, with no details.
    * **Only approved content is published, pinned by digest**: publishing needs
      ``knowledge.publish``, ownership of the source scenario and an approved revision. The
      entry keeps its own copy of the topology and the revision's content hash, which is
      re-checked on every use, so later changes to the source scenario never reach the entry.
    * **Use is a copy** (D15): :meth:`snapshot` is the scenario service's library hook; it
      needs the *use* right on a published entry and the scenario service records the origin.
    * **Untrusted content** (invariant 14): script and metadata sizes are checked before
      anything else; uploads are size-checked as they arrive (against the declared size and
      the per-kind limit), content-sniffed against a closed allow-list and compared with the
      declared type; a video link is stored as text after a scheme check and never fetched;
      scripts are rendered by an escaping renderer with an allow-list of link schemes.
    * **Asset integrity**: blobs are content-addressed, checksummed on write and verified in
      full on every read; a blob that no longer matches is never served.
    * **Per-tenant quota** on stored plus in-flight upload bytes.
    * Every state change emits an audit event carrying the actor and the entry ID, and a
      refused attempt emits a failure event with the stable reason code. Events carry IDs,
      counts and digests, never script text, URLs or content.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, BinaryIO, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import ValidationError

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    CanvasLayout,
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    PolicyDeniedError,
    Principal,
    canonical_hash,
)
from cyberrange.knowledge.blobs import BlobStore
from cyberrange.knowledge.errors import (
    AssetCorruptError,
    ContentTooLargeError,
    EntryNotFoundError,
    EntryStateError,
    EntryVersionConflictError,
    KnowledgeQuotaError,
    UploadRejectedError,
)
from cyberrange.knowledge.markdown import MAX_SCRIPT_BYTES, render_markdown
from cyberrange.knowledge.models import (
    MAX_URL_LENGTH,
    Asset,
    AssetKind,
    Entry,
    EntryAudience,
    EntryMetadata,
    EntrySharing,
    EntryStatus,
    EntryVersion,
    ScriptVersion,
    Upload,
    VideoRef,
    clean_text,
    safe_filename,
)
from cyberrange.knowledge.sniff import (
    ATTACHMENT_TYPES,
    HEAD_BYTES,
    TEXT_DECLARATIONS,
    VIDEO_TYPES,
    check_declared,
    sniff,
)
from cyberrange.knowledge.store import KnowledgeStore
from cyberrange.policy.catalog import KNOWLEDGE_MANAGE, KNOWLEDGE_PUBLISH, KNOWLEDGE_VIEW
from cyberrange.scenarios import Caller, LibrarySnapshot, Right, ScenarioService

SUBJECT = "library_entry"
MAX_METADATA_BYTES = 64 * 1024
MAX_ASSETS_PER_ENTRY = 50


@runtime_checkable
class KnowledgePermissions(Protocol):
    """Answers whether a principal holds a knowledge permission (the catalog, T48)."""

    def holds(self, principal: Principal, permission: str) -> bool: ...


@dataclass(frozen=True)
class Limits:
    """Operator limits (``Settings``): D12's 500 MB video default, per-tenant storage quota."""

    max_video_bytes: int = 500 * 1024 * 1024
    max_attachment_bytes: int = 25 * 1024 * 1024
    tenant_quota_bytes: int = 5 * 1024 * 1024 * 1024
    max_chunk_bytes: int = 1024 * 1024
    max_assets_per_entry: int = MAX_ASSETS_PER_ENTRY
    upload_ttl_seconds: int = 24 * 60 * 60
    """An upload not completed within this time is abandoned: it is reaped (its declared bytes
    leave the quota and its staged file is deleted) and continuing it is not found."""
    max_uploads_per_tenant: int = 20
    """Uploads in progress at once per tenant."""


@dataclass(frozen=True)
class EntryRow:
    """One entry as listed: the caller's right, the current version and the searchable text."""

    entry: Entry
    version: EntryVersion
    right: Right
    text: str
    """Title, summary, category, tags, products and the current script text, for search."""


@dataclass(frozen=True)
class EntryDetail:
    entry: Entry
    version: EntryVersion
    right: Right
    manage: bool
    script: ScriptVersion | None
    assets: tuple[Asset, ...]


@dataclass(frozen=True)
class AssetStream:
    asset: Asset
    handle: BinaryIO
    """Open, positioned at the start, verified against the asset's checksum."""


class KnowledgeService:
    def __init__(
        self,
        *,
        store: KnowledgeStore,
        blobs: BlobStore,
        scenarios: ScenarioService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: KnowledgePermissions,
        limits: Limits | None = None,
    ) -> None:
        self._store = store
        self._blobs = blobs
        self._scenarios = scenarios
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._permissions = permissions
        self._limits = limits or Limits()
        self._lock = threading.RLock()

    # ================================================================== access

    def _holds(self, principal: Principal, permission: str) -> bool:
        return self._permissions.holds(principal, permission)

    def is_manager(self, principal: Principal, entry: Entry) -> bool:
        """Holds ``knowledge.manage`` and the entry belongs to the principal's tenant."""
        return entry.tenant == principal.tenant and self._holds(principal, KNOWLEDGE_MANAGE)

    @staticmethod
    def audience_right(tenant: str, user: str, entry: Entry) -> Right | None:
        """The right the entry's own audience gives ``user`` of ``tenant`` (owner: edit)."""
        if entry.tenant == tenant and entry.owner == user:
            return Right.EDIT
        sharing = entry.sharing
        if sharing.audience is EntryAudience.PLATFORM:
            return sharing.right
        if entry.tenant != tenant:
            return None
        if sharing.audience is EntryAudience.TENANT:
            return sharing.right
        if sharing.audience is EntryAudience.USERS and user in sharing.users:
            return sharing.right
        return None

    def right(self, principal: Principal, entry: Entry) -> Right | None:
        """The caller's effective right on an entry, or ``None`` (not visible).

        An unpublished entry is visible to its owner and the tenant's curators only. A curator
        always sees the tenant's entries (to manage them) but gains no use or edit right from
        that."""
        owner = entry.tenant == principal.tenant and entry.owner == principal.id
        base = self.audience_right(principal.tenant, principal.id, entry)
        if not entry.published and not owner:
            base = None
        if self.is_manager(principal, entry) and base is None:
            return Right.VIEW
        return base

    def _correlation(self, correlation_id: str | None) -> str:
        return correlation_id or self._ids.new_id(IdPrefix.CORRELATION)

    def _emit(
        self,
        action: str,
        subject_id: str,
        principal: Principal,
        correlation_id: str,
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=principal.id,
                action=action,
                subject_type=SUBJECT,
                subject_id=subject_id[:200],
                tenant=principal.tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )

    @contextmanager
    def _attempt(
        self, action: str, principal: Principal, subject_id: str, correlation_id: str
    ) -> Iterator[None]:
        """Audit a refused attempt (failure event with the stable reason) and re-raise."""
        try:
            yield
        except EntryNotFoundError:
            raise  # answered uniformly; a probe is audited in ``_entry``
        except CyberRangeError as exc:
            self._emit(
                action,
                subject_id,
                principal,
                correlation_id,
                outcome=AuditOutcome.DENIED
                if isinstance(exc, PolicyDeniedError)
                else AuditOutcome.FAILURE,
                details={"reason": exc.code},
            )
            raise

    def _need(self, principal: Principal, permission: str, action: str) -> None:
        if not self._holds(principal, permission):
            self._emit(
                action,
                "-",
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={"reason": "permission_required", "permission": permission},
            )
            # shaped like a policy refusal: ``policy_denied`` with ``details.rule_ids``
            raise PolicyDeniedError(
                f"the {permission} permission is required",
                details={"permission": permission, "rule_ids": [f"permission.{permission}"]},
            )

    def _entry(
        self, principal: Principal, entry_id: str, need: Right = Right.VIEW, *, manage: bool = False
    ) -> tuple[Entry, Right]:
        """The entry if the caller may view it (else the one 404); a caller who can see it but
        lacks the right for the operation gets 403 ``library_right_required``."""
        try:
            entry = self._store.get_entry(entry_id)
        except EntryNotFoundError:
            entry = None
        held = None if entry is None else self.right(principal, entry)
        if entry is None or held is None:
            self._emit(
                "knowledge.access_denied",
                entry_id[:200],
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={"reason": "not_visible"},
            )
            raise EntryNotFoundError("library entry not found", details={})
        owner = entry.tenant == principal.tenant and entry.owner == principal.id
        allowed = held.covers(need) and (not manage or owner or self.is_manager(principal, entry))
        if not allowed:
            self._emit(
                "knowledge.access_denied",
                entry_id,
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={
                    "reason": "right_required",
                    "required": "manage" if manage else need.value,
                },
            )
            raise PolicyDeniedError(
                "the caller's right on this entry does not allow that",
                code="library_right_required",
                details={"required": "manage" if manage else need.value, "right": held.value},
            )
        return entry, held

    # ================================================================== checks

    @staticmethod
    def _metadata(data: EntryMetadata | Mapping[str, Any]) -> EntryMetadata:
        if isinstance(data, EntryMetadata):
            return data
        try:
            return EntryMetadata.parse(dict(data))
        except DomainValidationError:
            raise
        except ValidationError as exc:  # pragma: no cover - parse wraps these
            raise DomainValidationError("the entry metadata is not valid") from exc

    def _check_sharing(self, principal: Principal, sharing: EntrySharing) -> None:
        if sharing.audience is EntryAudience.PLATFORM and not self._holds(
            principal, KNOWLEDGE_MANAGE
        ):
            raise PolicyDeniedError(
                "publishing to every tenant needs the knowledge.manage permission",
                code="platform_audience_needs_manage",
                details={"permission": KNOWLEDGE_MANAGE},
            )

    @staticmethod
    def _check_script_text(markdown: str) -> str:
        # size first, on the encoded bytes, before anything reads the text further
        if len(markdown) > MAX_SCRIPT_BYTES or len(markdown.encode("utf-8")) > MAX_SCRIPT_BYTES:
            raise ContentTooLargeError(
                f"a demo script is at most {MAX_SCRIPT_BYTES} bytes",
                code="script_too_large",
                details={"max_bytes": MAX_SCRIPT_BYTES},
            )
        try:
            return clean_text(markdown, "script", multiline=True)
        except Exception as exc:
            raise DomainValidationError(
                "the script holds control characters or looks like a credential",
                code="script_invalid",
            ) from exc

    @staticmethod
    def validate_link(url: str) -> str:
        """An external video link: ``http`` or ``https``, a host, no credentials, no control
        characters or whitespace, at most 2048 characters. It is only stored, never fetched."""
        bad = DomainValidationError("the video link is not allowed", code="video_link_invalid")
        if not url or len(url) > MAX_URL_LENGTH:
            raise bad
        if any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise bad
        try:
            parts = urlsplit(url)
            host = parts.hostname
            parts.port  # noqa: B018  (raises ValueError on a malformed port)
        except ValueError:
            raise bad from None
        if parts.scheme not in ("http", "https") or not host:
            raise bad
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise bad
        return url

    # ================================================================== reads

    def _text_of(self, entry: Entry, version: EntryVersion, script: ScriptVersion | None) -> str:
        m = version.metadata
        return " ".join(
            [
                m.title,
                m.summary,
                m.category,
                *m.tags,
                *m.products,
                script.markdown if script else "",
            ]
        )

    def _latest_script(self, entry_id: str) -> ScriptVersion | None:
        scripts = self._store.scripts(entry_id)
        return scripts[-1] if scripts else None

    def list(
        self,
        principal: Principal,
        *,
        category: str | None = None,
        product: str | None = None,
        tag: str | None = None,
        status: EntryStatus | None = None,
    ) -> tuple[EntryRow, ...]:
        """Entries the caller may view (tenant's, and platform-wide ones), filtered. Without a
        ``status`` filter only published entries are listed; the owner's and the curators' own
        unpublished ones appear with ``status=unpublished``. Order: title, then ID."""
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.list")
        wanted = status or EntryStatus.PUBLISHED
        rows: list[EntryRow] = []
        for entry in self._store.entries_for(principal.tenant):
            right = self.right(principal, entry)
            if right is None or entry.status is not wanted:
                continue
            version = self._store.version(entry.id, entry.current_version)
            m = version.metadata
            if category is not None and m.category != category:
                continue
            if product is not None and product not in m.products:
                continue
            if tag is not None and tag not in m.tags:
                continue
            text = self._text_of(entry, version, self._latest_script(entry.id))
            rows.append(EntryRow(entry, version, right, text))
        rows.sort(key=lambda r: (r.version.metadata.title.lower(), r.entry.id))
        return tuple(rows)

    def get(self, principal: Principal, entry_id: str) -> EntryDetail:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.get")
        entry, right = self._entry(principal, entry_id)
        return self._detail(principal, entry, right)

    def _detail(self, principal: Principal, entry: Entry, right: Right) -> EntryDetail:
        return EntryDetail(
            entry=entry,
            version=self._store.version(entry.id, entry.current_version),
            right=right,
            manage=entry.tenant == principal.tenant
            and (entry.owner == principal.id or self.is_manager(principal, entry)),
            script=self._latest_script(entry.id),
            assets=self._store.assets(entry.id),
        )

    def versions(self, principal: Principal, entry_id: str) -> tuple[EntryVersion, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.versions")
        entry, _ = self._entry(principal, entry_id)
        return self._store.versions(entry.id)

    def version(self, principal: Principal, entry_id: str, number: int) -> EntryVersion:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.versions")
        entry, _ = self._entry(principal, entry_id)
        return self._store.version(entry.id, number)

    # ================================================================== publishing

    def publish(
        self,
        principal: Principal,
        *,
        scenario_id: str,
        metadata: EntryMetadata | Mapping[str, Any],
        revision_id: str | None = None,
        sharing: EntrySharing | None = None,
        script_markdown: str | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Publish an approved revision of a scenario the caller owns (or administers) as a new
        library entry, version 1. Needs ``knowledge.publish`` (and ``knowledge.manage`` for the
        platform audience)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.publish")
        sharing = sharing or EntrySharing()
        with self._lock, self._attempt("knowledge.publish", principal, scenario_id, cid):
            self._check_sharing(principal, sharing)
            meta = self._metadata(metadata)
            if script_markdown is not None:
                script_markdown = self._check_script_text(script_markdown)
            caller = Caller.of(principal)
            detail = self._scenarios.get(caller, scenario_id)  # the one scenario 404
            if not self._scenarios.can_manage(caller, detail.scenario):
                raise PolicyDeniedError(
                    "only the owner or an administrator may publish a scenario",
                    code="scenario_right_required",
                )
            revision = self._scenarios.approved_revision(caller, scenario_id, revision_id)
            version = self._snapshot(
                self._ids.new_id(IdPrefix.LIBRARY_ENTRY),
                1,
                meta,
                principal,
                scenario_id,
                revision,
                detail.scenario.layout,
            )
            now = self._clock.now()
            entry = Entry(
                id=version.entry_id,
                tenant=principal.tenant,
                owner=principal.id,
                created_at=now,
                updated_at=now,
                sharing=sharing,
            )
            script = (
                self._script_record(entry.id, 1, script_markdown, principal, "first version")
                if script_markdown
                else None
            )
            self._store.publish(entry, version, script)
            self._emit(
                "knowledge.publish",
                entry.id,
                principal,
                cid,
                details={
                    "scenario_id": scenario_id,
                    "revision_id": revision.id,
                    "digest": version.revision_digest,
                    "audience": sharing.audience.value,
                    "right": sharing.right.value,
                },
            )
            return self._detail(principal, entry, Right.EDIT)

    def _snapshot(
        self,
        entry_id: str,
        number: int,
        meta: EntryMetadata,
        principal: Principal,
        scenario_id: str,
        revision: Any,
        layout: CanvasLayout,
    ) -> EntryVersion:
        topology = revision.topology.without_layout()
        if topology.compute_hash() != revision.content_hash:
            raise InvariantViolationError(
                "the approved revision does not match its content hash",
                code="revision_digest_mismatch",
            )
        return EntryVersion(
            entry_id=entry_id,
            number=number,
            metadata=meta,
            author=principal.id,
            published_at=self._clock.now(),
            source_scenario_id=scenario_id,
            source_revision_id=revision.id,
            revision_digest=revision.content_hash,
            topology=topology,
            layout=layout,
        )

    def new_version(
        self,
        principal: Principal,
        entry_id: str,
        *,
        metadata: EntryMetadata | Mapping[str, Any],
        revision_id: str | None = None,
        use_latest: bool = False,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Publish the next version. By default it re-uses the pinned snapshot (a metadata and
        change-note update); ``revision_id`` or ``use_latest`` re-snapshots the source scenario
        (the caller must own or administer it and the revision must be approved). Needs the
        *edit* right and ``knowledge.publish``."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.version")
        with self._lock, self._attempt("knowledge.version", principal, entry_id, cid):
            entry, _ = self._entry(principal, entry_id, Right.EDIT)
            if expected_version is not None and expected_version != entry.current_version:
                raise EntryVersionConflictError(
                    f"entry {entry.id} is at version {entry.current_version}",
                    details={"current_version": entry.current_version},
                )
            meta = self._metadata(metadata)
            current = self._store.version(entry.id, entry.current_version)
            number = entry.current_version + 1
            if revision_id is None and not use_latest:
                version = EntryVersion(
                    entry_id=entry.id,
                    number=number,
                    metadata=meta,
                    author=principal.id,
                    published_at=self._clock.now(),
                    source_scenario_id=current.source_scenario_id,
                    source_revision_id=current.source_revision_id,
                    revision_digest=current.revision_digest,
                    topology=current.topology,
                    layout=current.layout,
                )
            else:
                caller = Caller.of(principal)
                detail = self._scenarios.get(caller, current.source_scenario_id)
                if not self._scenarios.can_manage(caller, detail.scenario):
                    raise PolicyDeniedError(
                        "only the owner or an administrator of the source scenario may re-publish",
                        code="scenario_right_required",
                    )
                revision = self._scenarios.approved_revision(
                    caller, current.source_scenario_id, revision_id
                )
                version = self._snapshot(
                    entry.id,
                    number,
                    meta,
                    principal,
                    current.source_scenario_id,
                    revision,
                    detail.scenario.layout,
                )
            updated = entry.evolve(
                current_version=number,
                updated_at=self._clock.now(),
                revision=entry.revision + 1,
                status=EntryStatus.PUBLISHED if entry.published else entry.status,
            )
            self._store.add_version(updated, version, expected_revision=entry.revision)
            self._emit(
                "knowledge.version",
                entry.id,
                principal,
                cid,
                details={
                    "version": number,
                    "revision_id": version.source_revision_id,
                    "digest": version.revision_digest,
                },
            )
            return self._detail(principal, updated, Right.EDIT)

    # ================================================================== lifecycle

    def set_sharing(
        self,
        principal: Principal,
        entry_id: str,
        sharing: EntrySharing,
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Change audience and right (owner or curator; the platform audience needs
        ``knowledge.manage``)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.sharing")
        with self._lock, self._attempt("knowledge.sharing", principal, entry_id, cid):
            entry, held = self._entry(principal, entry_id, Right.VIEW, manage=True)
            self._check_sharing(principal, sharing)
            updated = entry.evolve(
                sharing=sharing, updated_at=self._clock.now(), revision=entry.revision + 1
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(
                "knowledge.sharing",
                entry.id,
                principal,
                cid,
                details={
                    "audience": sharing.audience.value,
                    "right": sharing.right.value,
                    "users": len(sharing.users),
                },
            )
            return self._detail(principal, updated, self.right(principal, updated) or held)

    def unpublish(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        """Hide the entry from new use and from every reader but its owner and the curators.
        Scenarios already copied from it, and their recorded origin, are untouched."""
        return self._set_status(principal, entry_id, EntryStatus.UNPUBLISHED, correlation_id)

    def republish(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        return self._set_status(principal, entry_id, EntryStatus.PUBLISHED, correlation_id)

    def _set_status(
        self, principal: Principal, entry_id: str, status: EntryStatus, correlation_id: str | None
    ) -> EntryDetail:
        action = (
            "knowledge.unpublish" if status is EntryStatus.UNPUBLISHED else "knowledge.republish"
        )
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_VIEW, action)
        with self._lock, self._attempt(action, principal, entry_id, cid):
            entry, held = self._entry(principal, entry_id, Right.VIEW, manage=True)
            if entry.status is status:
                raise EntryStateError(
                    f"the entry is already {status.value}", details={"status": status.value}
                )
            updated = entry.evolve(
                status=status, updated_at=self._clock.now(), revision=entry.revision + 1
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(action, entry.id, principal, cid, details={"status": status.value})
            return self._detail(principal, updated, self.right(principal, updated) or held)

    # ================================================================== use

    def snapshot(
        self, entry_id: str, *, tenant: str, user: str, principal: Principal | None = None
    ) -> LibrarySnapshot:
        """The scenario service's library hook (:class:`~cyberrange.scenarios.LibraryLookup`):
        the current snapshot of a *published* entry if ``user`` of ``tenant`` holds the *use*
        right through the entry's audience; otherwise ``EntryNotFoundError`` (an entry the
        caller may not use is indistinguishable from none). The pinned digest is re-checked.
        When ``principal`` is given it must also hold ``knowledge.view`` (nobody copies an
        entry they cannot list); without it only the audience is checked."""
        try:
            entry = self._store.get_entry(entry_id)
        except EntryNotFoundError:
            raise EntryNotFoundError("library entry not found", details={}) from None
        held = self.audience_right(tenant, user, entry)
        if principal is not None and not self._holds(principal, KNOWLEDGE_VIEW):
            held = None  # the same answer as an entry the audience does not reach
        if not entry.published or held is None or not held.covers(Right.USE):
            raise EntryNotFoundError("library entry not found", details={})
        version = self._store.version(entry.id, entry.current_version)
        if version.topology.compute_hash() != version.revision_digest:
            raise InvariantViolationError(
                f"entry {entry.id} no longer matches its pinned digest",
                code="entry_corrupt",
                details={"entry_id": entry.id},
            )
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=user,
                action="knowledge.use",
                subject_type=SUBJECT,
                subject_id=entry.id,
                tenant=tenant,
                correlation_id=self._correlation(None),
                details={"version": version.number, "digest": version.revision_digest},
            )
        )
        meta = version.metadata
        return LibrarySnapshot(
            entry_id=entry.id,
            title=meta.title,
            topology=version.topology,
            summary=meta.summary,
            tags=meta.tags,
            layout=version.layout,
        )

    def use_right(self, principal: Principal, entry_id: str) -> EntryDetail:
        """Check that the caller may use the entry (the *use* right on a published entry) and
        return it; the one 404 for an invisible entry, 403 for view-only."""
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.use")
        entry, right = self._entry(principal, entry_id, Right.USE)
        if not entry.published:
            raise EntryNotFoundError("library entry not found", details={})
        return self._detail(principal, entry, right)

    # ================================================================== demo script

    def _script_record(
        self, entry_id: str, number: int, markdown: str, principal: Principal, note: str
    ) -> ScriptVersion:
        return ScriptVersion(
            entry_id=entry_id,
            number=number,
            markdown=markdown,
            author=principal.id,
            created_at=self._clock.now(),
            change_note=note,
            digest=canonical_hash({"markdown": markdown}),
        )

    def set_script(
        self,
        principal: Principal,
        entry_id: str,
        markdown: str,
        *,
        change_note: str = "",
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Save the demo script as the next version (needs *edit* and ``knowledge.publish``).
        Saving identical text changes nothing. ``expected_version`` is the script version the
        caller edited (0 for none); a stale one is a conflict."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.script")
        with self._lock, self._attempt("knowledge.script", principal, entry_id, cid):
            text = self._check_script_text(markdown)
            note = clean_text(change_note[:1000], "change note", multiline=True)
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            latest = self._latest_script(entry.id)
            current = latest.number if latest else 0
            if expected_version is not None and expected_version != current:
                raise EntryVersionConflictError(
                    "the script was changed meanwhile",
                    details={"current_script_version": current},
                )
            if latest is None or latest.markdown != text:
                self._store.add_script(
                    self._script_record(entry.id, current + 1, text, principal, note)
                )
                self._emit(
                    "knowledge.script",
                    entry.id,
                    principal,
                    cid,
                    details={"script_version": current + 1, "bytes": len(text.encode("utf-8"))},
                )
            return self._detail(principal, entry, right)

    def scripts(self, principal: Principal, entry_id: str) -> tuple[ScriptVersion, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.script")
        entry, _ = self._entry(principal, entry_id)
        return self._store.scripts(entry.id)

    def script(
        self, principal: Principal, entry_id: str, number: int | None = None
    ) -> ScriptVersion:
        """The script (latest, or version ``number``); an entry with none is a 404 as well."""
        scripts = self.scripts(principal, entry_id)
        chosen = [s for s in scripts if number is None or s.number == number]
        if not chosen:
            raise EntryNotFoundError("library entry not found", details={})
        return chosen[-1] if number is None else chosen[0]

    @staticmethod
    def render(script: ScriptVersion) -> str:
        """The script as safe HTML (see :mod:`cyberrange.knowledge.markdown`)."""
        return render_markdown(script.markdown)

    # ================================================================== video and assets

    def set_video_link(
        self,
        principal: Principal,
        entry_id: str,
        url: str,
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Set the demo video to an external link (stored as text, never fetched)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.video")
        with self._lock, self._attempt("knowledge.video", principal, entry_id, cid):
            link = self.validate_link(url)
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            updated = self._replace_video(entry, VideoRef(kind="link", url=link))
            self._emit("knowledge.video", entry.id, principal, cid, details={"kind": "link"})
            return self._detail(principal, updated, right)

    def clear_video(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.video")
        with self._lock, self._attempt("knowledge.video", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            updated = self._replace_video(entry, None)
            self._emit("knowledge.video", entry.id, principal, cid, details={"kind": "none"})
            return self._detail(principal, updated, right)

    def _replace_video(self, entry: Entry, video: VideoRef | None) -> Entry:
        previous = entry.video
        updated = entry.evolve(
            video=video, updated_at=self._clock.now(), revision=entry.revision + 1
        )
        self._store.update_entry(updated, expected_revision=entry.revision)
        if (
            previous is not None
            and previous.asset_id is not None
            and (video is None or video.asset_id != previous.asset_id)
        ):
            self._drop_asset(entry.id, previous.asset_id)
        return updated

    def _drop_asset(self, entry_id: str, asset_id: str) -> None:
        asset = self._store.asset(entry_id, asset_id)
        self._store.delete_asset(asset_id)
        if not self._store.digest_in_use(asset.digest):
            self._blobs.delete(asset.digest)

    def _limit_for(self, kind: AssetKind) -> int:
        return (
            self._limits.max_video_bytes if kind == "video" else self._limits.max_attachment_bytes
        )

    def _reject(
        self, principal: Principal, entry_id: str, cid: str, code: str, message: str
    ) -> UploadRejectedError:
        self._emit(
            "knowledge.upload.reject",
            entry_id,
            principal,
            cid,
            outcome=AuditOutcome.FAILURE,
            details={"reason": code},
        )
        return UploadRejectedError(message, code=code)

    def begin_upload(
        self,
        principal: Principal,
        entry_id: str,
        *,
        kind: AssetKind,
        name: str,
        declared_type: str,
        size: int,
        correlation_id: str | None = None,
    ) -> Upload:
        """Start a chunked upload of a demo video or an attachment. The declared size and type
        are checked now (limit, allow-list, quota) and the bytes again as they arrive."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, entry_id, cid):
            entry, _ = self._entry(principal, entry_id, Right.EDIT)
            if kind not in ("video", "attachment") or size < 1:
                raise self._reject(principal, entry.id, cid, "upload_invalid", "invalid upload")
            if size > self._limit_for(kind):
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "upload_too_large",
                    f"a {kind} is at most {self._limit_for(kind)} bytes",
                )
            declared = declared_type.split(";", 1)[0].strip().lower()
            allowed = VIDEO_TYPES if kind == "video" else ATTACHMENT_TYPES | TEXT_DECLARATIONS
            if declared not in allowed:
                raise self._reject(
                    principal, entry.id, cid, "type_not_allowed", "that file type is not allowed"
                )
            if len(self._store.assets(entry.id)) >= self._limits.max_assets_per_entry:
                raise self._reject(
                    principal, entry.id, cid, "too_many_assets", "the entry holds too many assets"
                )
            self._reap_expired(entry.tenant, principal, cid)
            if len(self._store.uploads_for(entry.tenant)) >= self._limits.max_uploads_per_tenant:
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "too_many_uploads",
                    "too many uploads are in progress; finish or abort one first",
                )
            self._check_quota(entry.tenant, size)
            upload = Upload(
                id=self._ids.new_id(IdPrefix.ASSET),
                entry_id=entry.id,
                tenant=entry.tenant,
                owner=principal.id,
                kind=kind,
                name=safe_filename(name),
                declared_type=declared,
                declared_size=size,
                created_at=self._clock.now(),
            )
            self._store.add_upload(upload)
            self._blobs.stage(upload.id)
            self._emit(
                "knowledge.upload.begin",
                entry.id,
                principal,
                cid,
                details={"asset_id": upload.id, "kind": kind, "size": size},
            )
            return upload

    def _is_expired(self, upload: Upload) -> bool:
        ttl = timedelta(seconds=self._limits.upload_ttl_seconds)
        return upload.created_at + ttl <= self._clock.now()

    def _reap_expired(self, tenant: str, principal: Principal, cid: str) -> None:
        """Delete the tenant's abandoned uploads (row and staged bytes) and audit each."""
        for upload in self._store.uploads_for(tenant):
            if self._is_expired(upload):
                self._abort(upload)
                self._emit(
                    "knowledge.upload.expire",
                    upload.entry_id,
                    principal,
                    cid,
                    details={
                        "asset_id": upload.id,
                        "owner": upload.owner,
                        "size": upload.declared_size,
                    },
                )

    def _check_quota(self, tenant: str, extra: int) -> None:
        if self._store.tenant_bytes(tenant) + extra > self._limits.tenant_quota_bytes:
            raise KnowledgeQuotaError(
                "the tenant's knowledge center storage quota would be exceeded",
                details={"quota_bytes": self._limits.tenant_quota_bytes},
            )

    def _upload(self, principal: Principal, upload_id: str) -> tuple[Upload, Entry]:
        """The upload of the caller (the uploader, still holding the edit right)."""
        try:
            upload = self._store.upload(upload_id)
        except CyberRangeError:
            upload = None
        if upload is None or upload.owner != principal.id or upload.tenant != principal.tenant:
            raise EntryNotFoundError("library entry not found", details={})
        if self._is_expired(upload):  # abandoned: gone, whoever asks
            self._abort(upload)
            self._emit(
                "knowledge.upload.expire",
                upload.entry_id,
                principal,
                self._correlation(None),
                details={
                    "asset_id": upload.id,
                    "owner": upload.owner,
                    "size": upload.declared_size,
                },
            )
            raise EntryNotFoundError("library entry not found", details={})
        entry, _ = self._entry(principal, upload.entry_id, Right.EDIT)
        return upload, entry

    def _abort(self, upload: Upload) -> None:
        self._blobs.discard_stage(upload.id)
        with contextlib.suppress(CyberRangeError):  # already gone
            self._store.delete_upload(upload.id)

    def append_chunk(
        self,
        principal: Principal,
        upload_id: str,
        offset: int,
        data: bytes,
        *,
        correlation_id: str | None = None,
    ) -> Upload:
        """Append the next chunk. ``offset`` must equal the bytes received so far (a repeated
        or skipped chunk is a conflict naming the real offset). A chunk past the declared size,
        over the chunk limit, or a first chunk that is not what was declared aborts the upload."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            if len(data) > self._limits.max_chunk_bytes:
                raise self._reject(
                    principal, entry.id, cid, "chunk_too_large", "the chunk is over the limit"
                )
            if offset != upload.received:
                raise EntryVersionConflictError(
                    "the chunk does not continue the upload",
                    code="upload_offset_conflict",
                    details={"received": upload.received},
                )
            if not data:
                raise self._reject(principal, entry.id, cid, "empty_chunk", "the chunk is empty")
            if upload.received + len(data) > upload.declared_size:
                self._abort(upload)
                raise self._reject(
                    principal, entry.id, cid, "upload_overrun", "more bytes than were declared"
                )
            if upload.received == 0:
                found = sniff(data[:HEAD_BYTES])
                if found is None or not check_declared(upload.declared_type, found):
                    self._abort(upload)
                    raise self._reject(
                        principal,
                        entry.id,
                        cid,
                        "type_mismatch" if found is not None else "type_not_allowed",
                        "the content is not the declared type or is not allowed",
                    )
            path = self._blobs.stage(upload.id)
            with path.open("ab") as handle:
                handle.write(data)
            updated = upload.evolve(received=upload.received + len(data))
            self._store.update_upload(updated, expected_received=upload.received)
            return updated

    def complete_upload(
        self, principal: Principal, upload_id: str, *, correlation_id: str | None = None
    ) -> Asset:
        """Finish an upload: the whole content must have arrived, sniff to an allowed type that
        matches the declaration, and pass the size and quota checks; it is then stored by its
        SHA-256 and recorded as an asset. A video becomes the entry's demo video."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            if upload.received != upload.declared_size:
                raise self._reject(
                    principal, entry.id, cid, "upload_incomplete", "not every byte has arrived"
                )
            head = self._blobs.head(upload.id, HEAD_BYTES)
            found = sniff(head)
            if found is None or not check_declared(upload.declared_type, found):
                self._abort(upload)
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "type_mismatch" if found is not None else "type_not_allowed",
                    "the content is not the declared type or is not allowed",
                )
            if (upload.kind == "video") != (found in VIDEO_TYPES):
                self._abort(upload)
                raise self._reject(
                    principal, entry.id, cid, "type_mismatch", "the content does not fit the kind"
                )
            digest, size, _ = self._blobs.commit(upload.id)
            asset = Asset(
                id=upload.id,
                entry_id=entry.id,
                tenant=entry.tenant,
                kind=upload.kind,
                name=upload.name,
                media_type=found,
                size=size,
                digest=digest,
                created_by=principal.id,
                created_at=self._clock.now(),
            )
            self._store.delete_upload(upload.id)  # the quota now counts the asset, not the upload
            self._store.add_asset(asset)
            if upload.kind == "video":
                self._replace_video(
                    self._store.get_entry(entry.id), VideoRef(kind="asset", asset_id=asset.id)
                )
            self._emit(
                "knowledge.upload.complete",
                entry.id,
                principal,
                cid,
                details={"asset_id": asset.id, "kind": asset.kind, "size": size, "digest": digest},
            )
            return asset

    def abort_upload(
        self, principal: Principal, upload_id: str, *, correlation_id: str | None = None
    ) -> None:
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            self._abort(upload)
            self._emit(
                "knowledge.upload.abort",
                entry.id,
                principal,
                cid,
                details={"asset_id": upload.id},
            )

    def remove_asset(
        self,
        principal: Principal,
        entry_id: str,
        asset_id: str,
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Remove an asset (needs *edit*). Its blob is deleted once no asset references it."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.asset.remove")
        with self._lock, self._attempt("knowledge.asset.remove", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            self._store.asset(entry.id, asset_id)  # AssetNotFoundError
            if entry.video is not None and entry.video.asset_id == asset_id:
                entry = self._replace_video(entry, None)  # drops the asset as well
            else:
                self._drop_asset(entry.id, asset_id)
            self._emit(
                "knowledge.asset.remove", entry.id, principal, cid, details={"asset_id": asset_id}
            )
            return self._detail(principal, entry, right)

    def assets(self, principal: Principal, entry_id: str) -> tuple[Asset, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.asset")
        entry, _ = self._entry(principal, entry_id)
        return self._store.assets(entry.id)

    def open_asset(self, principal: Principal, entry_id: str, asset_id: str) -> AssetStream:
        """Authorise and open an asset for download. Called for **every** request (a range
        request is a request): permission, visibility and the checksum are all checked now."""
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.asset")
        entry, _ = self._entry(principal, entry_id)
        asset = self._store.asset(entry.id, asset_id)
        try:
            handle = self._blobs.open_verified(asset.digest)
        except AssetCorruptError:
            self._emit(
                "knowledge.asset.corrupt",
                entry.id,
                principal,
                self._correlation(None),
                outcome=AuditOutcome.FAILURE,
                details={"asset_id": asset.id, "digest": asset.digest},
            )
            raise
        return AssetStream(asset, handle)
