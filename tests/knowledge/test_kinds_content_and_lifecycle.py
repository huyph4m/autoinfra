"""T81 criteria 2-9 at the service level (parametrized over in-memory and sqlite stores):
blog blocks & limits, video-demo chapters, presentation declaration, draft/publish/unpublish/
republish lifecycle, visibility & rights across kinds, related entries, search & visible counts,
no-fetch external links, quota, audit events, secret marker screening, and draft deletion."""

from __future__ import annotations

import socket
import urllib.request
from pathlib import Path

import pytest

from cyberrange.domain import (
    DomainValidationError,
    KnowledgeKind,
    PolicyDeniedError,
)
from cyberrange.knowledge import (
    MAX_BLOCK_TEXT_BYTES,
    MAX_BLOG_BLOCKS,
    MAX_BLOG_TEXT_BYTES,
    AssetNotFoundError,
    BlogTextBlock,
    ContentTooLargeError,
    EntryAudience,
    EntryNotFoundError,
    EntrySharing,
    EntryStateError,
    EntryStatus,
    EntryVersionConflictError,
    KnowledgeQuotaError,
    KnowledgeService,
    Limits,
    UploadRejectedError,
)
from cyberrange.scenarios import Caller, Right

from .conftest import (
    ADMIN,
    ALICE,
    BOB,
    CAROL,
    CURATOR,
    METADATA,
    MP4,
    NOPERM,
    PDF,
    PNG,
    VEE,
    ZADMIN,
    ZED,
    World,
    build,
    upload,
)


def _blobs(world: World) -> list[Path]:
    return [p for p in (world.root / "kc" / "blobs").rglob("*") if p.is_file()]


def _staged(world: World) -> list[Path]:
    return list((world.root / "kc" / "staging").iterdir())


# ------------------------------------------------------- criterion 2: blog content & blocks


def test_blog_blocks_round_trip_add_remove_reorder_and_cover_image(world: World) -> None:
    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Tuning IPS thresholds"},
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
    )
    eid = draft.entry.id
    assert draft.entry.kind is KnowledgeKind.BLOG
    assert draft.entry.status is EntryStatus.DRAFT
    assert draft.version is None and draft.version_number == 0

    cover = upload(world, ALICE, eid, PNG, kind="image", name="cover.png", declared="image/png")
    vid1 = upload(world, ALICE, eid, MP4, kind="video", name="clip1.mp4", declared="video/mp4")
    vid2 = upload(
        world,
        ALICE,
        eid,
        MP4 + b"\x02",
        kind="video",
        name="clip2.mp4",
        declared="video/mp4",
    )
    doc = upload(
        world, ALICE, eid, PDF, kind="document", name="guide.pdf", declared="application/pdf"
    )
    img = upload(
        world, ALICE, eid, PNG + b"\x01", kind="image", name="diagram.png", declared="image/png"
    )
    # Two uploaded videos coexist on a blog without replacing one another
    assert {a.id for a in svc.assets(ALICE, eid)} == {
        cover.id,
        vid1.id,
        vid2.id,
        doc.id,
        img.id,
    }

    saved = svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "Tuning IPS thresholds"},
        blog={
            "cover_asset_id": cover.id,
            "blocks": [
                {"id": "b_intro", "kind": "text", "markdown": "# Intro\n\nBaseline setup."},
                {
                    "id": "b_vupload",
                    "kind": "video",
                    "video": {"kind": "asset", "asset_id": vid1.id},
                    "caption": "Lab capture",
                },
                {
                    "id": "b_vlink",
                    "kind": "video",
                    "video": {"kind": "link", "url": "https://videos.example.org/walkthrough"},
                },
                {"id": "b_doc", "kind": "document", "asset_id": doc.id, "title": "Runbook PDF"},
                {"id": "b_img", "kind": "image", "asset_id": img.id, "alt": "Topology"},
            ],
        },
    )
    assert saved.draft is not None and saved.draft.blog is not None
    assert saved.draft.blog.cover_asset_id == cover.id
    assert [b.id for b in saved.draft.blog.blocks] == [
        "b_intro",
        "b_vupload",
        "b_vlink",
        "b_doc",
        "b_img",
    ]

    # Remove b_vlink, add b_outro, and reorder blocks -> round-trips cleanly
    reordered = svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "Tuning IPS thresholds"},
        blog={
            "cover_asset_id": cover.id,
            "blocks": [
                {"id": "b_img", "kind": "image", "asset_id": img.id, "alt": "Topology"},
                {"id": "b_intro", "kind": "text", "markdown": "# Intro\n\nUpdated baseline."},
                {"id": "b_doc", "kind": "document", "asset_id": doc.id, "title": "Runbook PDF"},
                {
                    "id": "b_vupload",
                    "kind": "video",
                    "video": {"kind": "asset", "asset_id": vid2.id},
                },
                {"id": "b_outro", "kind": "text", "markdown": "## Summary\n\nDone."},
            ],
        },
    )
    published = svc.publish_draft(ALICE, eid)
    assert published.version is not None and published.version.number == 1
    assert published.version.blog is not None
    assert [b.id for b in published.version.blog.blocks] == [
        "b_img",
        "b_intro",
        "b_doc",
        "b_vupload",
        "b_outro",
    ]
    assert reordered.entry.id == eid
    # Reader in tenant sees exact block order and cover
    read_by_bob = svc.get(BOB, eid)
    assert read_by_bob.version is not None and read_by_bob.version.blog is not None
    assert read_by_bob.version.blog.cover_asset_id == cover.id
    assert [b.id for b in read_by_bob.version.blog.blocks] == [
        "b_img",
        "b_intro",
        "b_doc",
        "b_vupload",
        "b_outro",
    ]


def test_blog_enforces_block_count_text_size_asset_ownership_and_safe_markdown(
    world: World,
) -> None:
    svc = world.service
    other = svc.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA)
    other_img = upload(
        world, ALICE, other.entry.id, PNG, kind="image", name="other.png", declared="image/png"
    )

    draft = svc.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA)
    eid = draft.entry.id
    own_pdf = upload(
        world, ALICE, eid, PDF, kind="document", name="own.pdf", declared="application/pdf"
    )

    # Block count limit
    with pytest.raises(ContentTooLargeError) as many:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            blog={
                "blocks": [{"kind": "text", "markdown": "x"} for _ in range(MAX_BLOG_BLOCKS + 1)]
            },
        )
    assert many.value.code == "too_many_blocks"

    # Single block text size limit
    with pytest.raises(ContentTooLargeError) as big_block:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            blog={"blocks": [{"kind": "text", "markdown": "a" * (MAX_BLOCK_TEXT_BYTES + 1)}]},
        )
    assert big_block.value.code == "block_text_too_large"

    # Total blog text size limit across valid individual blocks
    chunk = "a" * MAX_BLOCK_TEXT_BYTES
    needed = (MAX_BLOG_TEXT_BYTES // MAX_BLOCK_TEXT_BYTES) + 1
    with pytest.raises(ContentTooLargeError) as big_total:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            blog={"blocks": [{"kind": "text", "markdown": chunk} for _ in range(needed)]},
        )
    assert big_total.value.code == "blog_text_too_large"

    # Asset belonging to another entry (or nonexistent) is refused
    for bad_block in (
        {"kind": "image", "asset_id": other_img.id},
        {"kind": "document", "asset_id": "ast_999999"},
        {"kind": "video", "video": {"kind": "asset", "asset_id": other_img.id}},
    ):
        with pytest.raises(DomainValidationError) as foreign:
            svc.save_draft(ALICE, eid, metadata=METADATA, blog={"blocks": [bad_block]})
        assert foreign.value.code == "asset_not_in_entry"

    with pytest.raises(DomainValidationError) as bad_cover:
        svc.save_draft(
            ALICE, eid, metadata=METADATA, blog={"cover_asset_id": other_img.id, "blocks": []}
        )
    assert bad_cover.value.code == "asset_not_in_entry"

    # Wrong media type on same entry (PDF in an image block) is refused
    with pytest.raises(DomainValidationError) as mismatch:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            blog={"blocks": [{"kind": "image", "asset_id": own_pdf.id}]},
        )
    assert mismatch.value.code == "asset_type_mismatch"

    # Duplicate block IDs refused
    with pytest.raises(DomainValidationError) as dup:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            blog={
                "blocks": [
                    {"id": "same", "kind": "text", "markdown": "one"},
                    {"id": "same", "kind": "text", "markdown": "two"},
                ]
            },
        )
    assert dup.value.code == "duplicate_block_id"

    # Hostile Markdown rendered safely without active content
    hostile = (
        "# Heading\n\n<script>alert('xss')</script>\n\n"
        "[evil](javascript:evil) and [evil2](javascript:alert(1)) "
        "and [ent](&#106;avascript:evil) and [good](https://example.org/doc)\n"
    )
    saved = svc.save_draft(
        ALICE, eid, metadata=METADATA, blog={"blocks": [{"kind": "text", "markdown": hostile}]}
    )
    assert saved.draft is not None and saved.draft.blog is not None
    tb = saved.draft.blog.blocks[0]
    assert isinstance(tb, BlogTextBlock)
    html = KnowledgeService.render_text(tb.markdown)
    assert "<script>" not in html.lower() and "&lt;script&gt;" in html.lower()
    assert 'href="javascript' not in html.lower() and '<a href="javascript' not in html.lower()
    assert "javascript:evil" not in html.lower()
    assert 'href="https://example.org/doc"' in html


# --------------------------------------------- criterion 3: video_demo & presentation kinds


def test_video_demo_chapters_poster_description_and_refusals(world: World) -> None:
    svc = world.service
    draft = svc.create_draft(ALICE, kind=KnowledgeKind.VIDEO_DEMO, metadata=METADATA)
    eid = draft.entry.id

    # Cannot publish a video_demo before setting its video
    with pytest.raises(DomainValidationError) as no_vid:
        svc.publish_draft(ALICE, eid)
    assert no_vid.value.code == "video_required"

    # Non-strictly-increasing chapter timestamps are refused with chapters_not_increasing
    for bad_chapters in (
        [
            {"title": "Intro", "timestamp_seconds": 10},
            {"title": "Same", "timestamp_seconds": 10},
        ],
        [
            {"title": "Later", "timestamp_seconds": 30},
            {"title": "Earlier", "timestamp_seconds": 15},
        ],
    ):
        with pytest.raises(DomainValidationError) as non_inc:
            svc.save_draft(
                ALICE,
                eid,
                metadata=METADATA,
                video_demo={
                    "video": {"kind": "link", "url": "https://videos.example.org/demo"},
                    "chapters": bad_chapters,
                },
            )
        assert non_inc.value.code == "chapters_not_increasing"

    # Negative timestamp or blank chapter title refused with stable codes
    with pytest.raises(DomainValidationError) as neg:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            video_demo={"chapters": [{"title": "Bad", "timestamp_seconds": -5}]},
        )
    assert neg.value.code == "chapters_invalid"

    with pytest.raises(DomainValidationError) as blank_title:
        svc.save_draft(
            ALICE,
            eid,
            metadata=METADATA,
            video_demo={"chapters": [{"title": "   ", "timestamp_seconds": 0}]},
        )
    assert blank_title.value.code == "chapter_title_blank"

    # Valid video upload + optional poster + Markdown description + strictly increasing chapters
    vid = upload(world, ALICE, eid, MP4, kind="video", name="demo.mp4", declared="video/mp4")
    poster = upload(world, ALICE, eid, PNG, kind="image", name="poster.png", declared="image/png")
    svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "EDR walkthrough"},
        video_demo={
            "video": {"kind": "asset", "asset_id": vid.id},
            "poster_asset_id": poster.id,
            "description": "# Walkthrough\n\n<script>nope()</script> [ok](https://example.org/a)",
            "chapters": [
                {"title": "Overview", "timestamp_seconds": 0},
                {"title": "Detection", "timestamp_seconds": 45},
                {"title": "Containment", "timestamp_seconds": 130},
            ],
        },
    )
    published = svc.publish_draft(ALICE, eid)
    assert published.version is not None and published.version.video_demo is not None
    vd = published.version.video_demo
    assert vd.video is not None and vd.video.asset_id == vid.id
    assert vd.poster_asset_id == poster.id
    assert [c.timestamp_seconds for c in vd.chapters] == [0, 45, 130]
    assert "<script>" not in KnowledgeService.render_text(vd.description).lower()


def test_presentation_kind_is_declared_and_requires_deck_to_publish(world: World) -> None:
    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.PRESENTATION,
        metadata={**METADATA, "title": "NGFW POC Deck"},
    )
    assert draft.entry.kind is KnowledgeKind.PRESENTATION
    assert draft.entry.status is EntryStatus.DRAFT
    with pytest.raises(DomainValidationError) as err:
        svc.publish_draft(ALICE, draft.entry.id)
    assert err.value.code == "presentation_deck_required"


# ----------------------------------------- criterion 4: draft / publish / version lifecycle


def test_draft_visible_only_to_owner_and_curators_and_lifecycle_versions_immutably(
    world: World,
) -> None:
    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Draft v1"},
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.EDIT),
        blog={"blocks": [{"id": "b1", "kind": "text", "markdown": "Version one text."}]},
    )
    eid = draft.entry.id
    doc = upload(world, ALICE, eid, PDF, kind="document", name="v1.pdf", declared="application/pdf")
    svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "Draft v1"},
        blog={
            "blocks": [
                {"id": "b1", "kind": "text", "markdown": "Version one text."},
                {"id": "b2", "kind": "document", "asset_id": doc.id},
            ]
        },
    )

    # Owner and same-tenant curators (ADMIN, CURATOR) see the draft; everyone else gets 404
    for allowed in (ALICE, ADMIN, CURATOR):
        assert svc.get(allowed, eid).entry.status is EntryStatus.DRAFT
        assert eid in {r.entry.id for r in svc.list(allowed, status=EntryStatus.DRAFT)}

    for outsider in (BOB, CAROL, VEE, ZED, ZADMIN):
        assert svc.list(outsider) == ()
        assert svc.list(outsider, status=EntryStatus.DRAFT) == ()
        assert svc.counts(outsider).total == 0
        assert svc.counts(outsider, status=EntryStatus.DRAFT).total == 0
        with pytest.raises(EntryNotFoundError) as hidden:
            svc.get(outsider, eid)
        assert hidden.value.details == {}
        with pytest.raises(EntryNotFoundError):
            svc.open_asset(outsider, eid, doc.id)

    # Unpublish/republish on a never-published draft is refused
    for fn in (svc.unpublish, svc.republish):
        with pytest.raises(EntryStateError) as state_err:
            fn(ALICE, eid)
        assert state_err.value.code == "entry_not_published"

    # Publish -> immutable version 1
    with pytest.raises(EntryVersionConflictError):
        svc.save_draft(ALICE, eid, metadata=METADATA, blog={"blocks": []}, expected_revision=99)
    v1 = svc.publish_draft(ALICE, eid, change_note="initial release")
    assert v1.entry.status is EntryStatus.PUBLISHED and v1.version_number == 1
    assert svc.get(BOB, eid).version_number == 1

    # Publishing again with no staged draft changes is refused
    with pytest.raises(EntryStateError) as no_changes:
        svc.publish_draft(ALICE, eid)
    assert no_changes.value.code == "no_draft_changes"

    # Edit published entry -> stages working draft while v1 stays live & immutable for readers!
    svc.set_sharing(ALICE, eid, EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW))
    staged = svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "Published v2"},
        blog={"blocks": [{"id": "b1", "kind": "text", "markdown": "Version two text."}]},
    )
    assert staged.draft is not None and staged.draft.metadata.title == "Published v2"
    # Reader with VIEW right still sees v1 and no draft
    bob_view = svc.get(BOB, eid)
    assert bob_view.metadata.title == "Draft v1" and bob_view.draft is None

    # Publish again -> creates version 2; version 1 remains immutable in version history
    v2 = svc.publish_draft(ALICE, eid, change_note="second release")
    assert v2.version_number == 2 and v2.metadata.title == "Published v2"
    assert [v.number for v in svc.versions(BOB, eid)] == [1, 2]
    assert svc.version(BOB, eid, 1).metadata.title == "Draft v1"
    assert svc.version(BOB, eid, 2).metadata.title == "Published v2"

    # Unpublish hides from audience; republish restores
    svc.unpublish(ALICE, eid)
    with pytest.raises(EntryNotFoundError):
        svc.get(BOB, eid)
    assert svc.get(ALICE, eid).entry.status is EntryStatus.UNPUBLISHED
    assert svc.get(CURATOR, eid).entry.status is EntryStatus.UNPUBLISHED

    svc.republish(CURATOR, eid)
    assert svc.get(BOB, eid).version_number == 2


# --------------------------------------------- criterion 5: rights, audience & non-scenario use


@pytest.mark.parametrize(
    "kind", [KnowledgeKind.BLOG, KnowledgeKind.VIDEO_DEMO, KnowledgeKind.PRESENTATION]
)
def test_non_scenario_entries_refuse_use_right_and_platform_never_grants_edit(
    world: World, kind: KnowledgeKind
) -> None:
    svc = world.service
    # Sharing with right="use" on non-scenario refused at creation and on set_sharing
    with pytest.raises(DomainValidationError) as create_use:
        svc.create_draft(
            ALICE,
            kind=kind,
            metadata=METADATA,
            sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.USE),
        )
    assert create_use.value.code == "use_not_supported_for_kind"

    draft = svc.create_draft(
        ALICE,
        kind=kind,
        metadata=METADATA,
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
    )
    eid = draft.entry.id
    with pytest.raises(DomainValidationError) as share_use:
        svc.set_sharing(ALICE, eid, EntrySharing(audience=EntryAudience.TENANT, right=Right.USE))
    assert share_use.value.code == "use_not_supported_for_kind"

    # Platform audience never grants edit
    with pytest.raises(DomainValidationError) as plat_edit:
        svc.set_sharing(ADMIN, eid, {"audience": "platform", "right": "edit", "users": []})
    assert plat_edit.value.code == "platform_edit_forbidden"

    # Stranger gets uniform 404 on use_right/snapshot; owner gets use_not_supported_for_kind
    with pytest.raises(EntryNotFoundError):
        svc.use_right(BOB, eid)
    with pytest.raises(EntryNotFoundError):
        svc.snapshot(eid, principal=BOB)

    with pytest.raises(EntryStateError) as owner_use:
        svc.use_right(ALICE, eid)
    assert owner_use.value.code == "use_not_supported_for_kind"
    with pytest.raises(EntryStateError) as owner_snap:
        svc.snapshot(eid, principal=ALICE)
    assert owner_snap.value.code == "use_not_supported_for_kind"
    with pytest.raises(EntryStateError):
        world.scenarios.create_from_library(Caller.of(ALICE), principal=ALICE, entry_id=eid)


def test_audience_enforced_on_block_asset_download_and_unpublished_draft_assets(
    world: World,
) -> None:
    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata=METADATA,
        sharing=EntrySharing(audience=EntryAudience.USERS, right=Right.VIEW, users=("bob",)),
    )
    eid = draft.entry.id
    doc_v1 = upload(
        world, ALICE, eid, PDF, kind="document", name="v1.pdf", declared="application/pdf"
    )
    svc.save_draft(
        ALICE,
        eid,
        metadata=METADATA,
        blog={"blocks": [{"kind": "document", "asset_id": doc_v1.id}]},
    )
    svc.publish_draft(ALICE, eid)

    # Named user BOB can download v1 block asset; CAROL (same tenant, not in users) & ZED get 404
    with svc.open_asset(BOB, eid, doc_v1.id).handle as h:
        assert h.read() == PDF
    for denied_user in (CAROL, ZED):
        with pytest.raises(EntryNotFoundError):
            svc.open_asset(denied_user, eid, doc_v1.id)

    # Author uploads new asset for draft v2 (not yet published): BOB (VIEW) cannot download yet!
    doc_v2 = upload(
        world,
        ALICE,
        eid,
        PDF + b"%v2\n",
        kind="document",
        name="v2.pdf",
        declared="application/pdf",
    )
    svc.save_draft(
        ALICE,
        eid,
        metadata=METADATA,
        blog={"blocks": [{"kind": "document", "asset_id": doc_v2.id}]},
    )
    assert [a.id for a in svc.assets(BOB, eid)] == [doc_v1.id]
    with pytest.raises(AssetNotFoundError):
        svc.open_asset(BOB, eid, doc_v2.id)
    # Editor ALICE can open both
    svc.open_asset(ALICE, eid, doc_v2.id).handle.close()

    # Once v2 is published, BOB can download both v2 and historical v1
    svc.publish_draft(ALICE, eid)
    assert {a.id for a in svc.assets(BOB, eid)} == {doc_v1.id, doc_v2.id}
    svc.open_asset(BOB, eid, doc_v2.id).handle.close()


# ----------------------------------------- criterion 6: search, filters & visible counts


def test_search_filters_and_per_kind_counts_respect_visibility(world: World) -> None:
    svc = world.service
    scn = world.publish(
        ALICE,
        title="Gamma Scenario",
        category="network",
        products=["acme-fw"],
        tags=["bgp"],
        script="configure bgp peering",
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.USE),
    )

    blog_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={
            **METADATA,
            "title": "Alpha Blog",
            "category": "detection",
            "products": ["acme-ips"],
            "tags": ["tuning"],
            "summary": "false positive reduction",
        },
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
        blog={"blocks": [{"kind": "text", "markdown": "adjust hyperscan signature thresholds"}]},
    )
    blog = svc.publish_draft(ALICE, blog_d.entry.id)

    vd_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.VIDEO_DEMO,
        metadata={
            **METADATA,
            "title": "Beta Video",
            "category": "detection",
            "products": ["acme-edr"],
            "tags": ["triage"],
        },
        sharing=EntrySharing(audience=EntryAudience.USERS, right=Right.VIEW, users=("bob",)),
        video_demo={
            "video": {"kind": "link", "url": "https://videos.example.org/edr"},
            "description": "telemetry containment walkthrough",
            "chapters": [{"title": "Process tree isolation", "timestamp_seconds": 0}],
        },
    )
    vd = svc.publish_draft(ALICE, vd_d.entry.id)

    # Private blog & draft presentation (visible only to ALICE and CURATOR/ADMIN)
    priv_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Private Notes", "category": "detection"},
        sharing=EntrySharing(audience=EntryAudience.PRIVATE, right=Right.VIEW),
        blog={"blocks": [{"kind": "text", "markdown": "hyperscan secret-free internal notes"}]},
    )
    svc.publish_draft(ALICE, priv_d.entry.id)
    svc.create_draft(
        ALICE,
        kind=KnowledgeKind.PRESENTATION,
        metadata={**METADATA, "title": "Draft Deck", "category": "detection"},
    )

    # Deterministic order: title case-insensitive, then ID
    assert [r.entry.id for r in svc.list(BOB)] == [blog.entry.id, vd.entry.id, scn.entry.id]
    assert [r.entry.id for r in svc.list(CAROL)] == [blog.entry.id, scn.entry.id]
    assert svc.list(ZED) == ()

    # Search covers title, tags, summary and body text across kinds
    assert [r.entry.id for r in svc.list(BOB, q="hyperscan")] == [blog.entry.id]
    assert [r.entry.id for r in svc.list(BOB, q="false positive")] == [blog.entry.id]
    assert [r.entry.id for r in svc.list(BOB, q="containment")] == [vd.entry.id]
    assert [r.entry.id for r in svc.list(BOB, q="process tree")] == [vd.entry.id]
    assert [r.entry.id for r in svc.list(BOB, q="peering")] == [scn.entry.id]

    # Filters: kind, category, product
    assert [r.entry.id for r in svc.list(BOB, kind=KnowledgeKind.BLOG)] == [blog.entry.id]
    assert [r.entry.id for r in svc.list(BOB, kind=KnowledgeKind.VIDEO_DEMO)] == [vd.entry.id]
    assert [r.entry.id for r in svc.list(BOB, category="detection")] == [blog.entry.id, vd.entry.id]
    assert [r.entry.id for r in svc.list(BOB, product="acme-edr")] == [vd.entry.id]

    # Counts per kind include ONLY what the caller may see
    bob_counts = svc.counts(BOB)
    assert bob_counts.total == 3
    assert dict(bob_counts.by_kind) == {
        KnowledgeKind.SCENARIO: 1,
        KnowledgeKind.BLOG: 1,
        KnowledgeKind.PRESENTATION: 0,
        KnowledgeKind.VIDEO_DEMO: 1,
    }
    carol_counts = svc.counts(CAROL)
    assert carol_counts.total == 2
    assert dict(carol_counts.by_kind) == {
        KnowledgeKind.SCENARIO: 1,
        KnowledgeKind.BLOG: 1,
        KnowledgeKind.PRESENTATION: 0,
        KnowledgeKind.VIDEO_DEMO: 0,
    }
    alice_counts = svc.counts(ALICE)
    assert alice_counts.total == 4 and alice_counts.by_kind[KnowledgeKind.BLOG] == 2
    alice_drafts = svc.counts(ALICE, status=EntryStatus.DRAFT)
    assert alice_drafts.total == 1 and alice_drafts.by_kind[KnowledgeKind.PRESENTATION] == 1
    assert svc.counts(ZED).total == 0

    with pytest.raises(PolicyDeniedError):
        svc.counts(NOPERM)


# --------------------------------------------------- criterion 7: related entries


def test_related_entries_omit_invisible_targets_with_no_hint(world: World) -> None:
    svc = world.service
    public_scn = world.publish(
        ALICE,
        title="Public Scenario",
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.USE),
    )
    bob_only_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Bob Only Blog"},
        sharing=EntrySharing(audience=EntryAudience.USERS, right=Right.VIEW, users=("bob",)),
        blog={"blocks": [{"kind": "text", "markdown": "for bob"}]},
    )
    bob_only = svc.publish_draft(ALICE, bob_only_d.entry.id)

    private_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Alice Private"},
        sharing=EntrySharing(audience=EntryAudience.PRIVATE, right=Right.VIEW),
        blog={"blocks": [{"kind": "text", "markdown": "private"}]},
    )
    private_e = svc.publish_draft(ALICE, private_d.entry.id)

    draft_only = svc.create_draft(
        ALICE, kind=KnowledgeKind.PRESENTATION, metadata={**METADATA, "title": "Unpublished Deck"}
    )

    hub_d = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Hub Article"},
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
        blog={"blocks": [{"kind": "text", "markdown": "see related"}]},
        related_entry_ids=[
            public_scn.entry.id,
            bob_only.entry.id,
            private_e.entry.id,
            draft_only.entry.id,
        ],
    )
    hub = svc.publish_draft(ALICE, hub_d.entry.id)

    # Self-relation and invisible/foreign targets when authoring are refused properly
    with pytest.raises(DomainValidationError) as self_rel:
        svc.set_related(ALICE, hub.entry.id, [hub.entry.id])
    assert self_rel.value.code == "self_related_entry"

    foreign_d = svc.create_draft(
        ZED,
        kind=KnowledgeKind.BLOG,
        metadata={**METADATA, "title": "Globex Secret"},
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
        blog={"blocks": [{"kind": "text", "markdown": "globex"}]},
    )
    foreign_blog = svc.publish_draft(ZED, foreign_d.entry.id)
    with pytest.raises(EntryNotFoundError) as foreign_rel:
        svc.set_related(ALICE, hub.entry.id, [foreign_blog.entry.id])
    assert foreign_rel.value.details == {}

    # Readers see ONLY the related entries visible to them, with zero hint of the rest
    assert [r.id for r in svc.get(ALICE, hub.entry.id).related_entries] == [
        public_scn.entry.id,
        bob_only.entry.id,
        private_e.entry.id,
        draft_only.entry.id,
    ]
    assert [r.id for r in svc.get(BOB, hub.entry.id).related_entries] == [
        public_scn.entry.id,
        bob_only.entry.id,
    ]
    assert [r.id for r in svc.get(CAROL, hub.entry.id).related_entries] == [public_scn.entry.id]

    # Unpublishing public_scn immediately hides it from CAROL's related list too
    svc.unpublish(ALICE, public_scn.entry.id)
    assert svc.get(CAROL, hub.entry.id).related_entries == ()


# --------------------- criteria 8 & 9: no-fetch, quota, audit, secrets & draft deletion


def test_external_links_never_fetched_and_all_state_changes_audited(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbid_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("the server must never fetch an external video link")

    monkeypatch.setattr(socket, "getaddrinfo", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)
    monkeypatch.setattr(socket.socket, "connect", forbid_network)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)

    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.VIDEO_DEMO,
        metadata=METADATA,
        video_demo={
            "video": {"kind": "link", "url": "https://169.254.169.254.invalid/demo.mp4"},
            "chapters": [{"title": "Start", "timestamp_seconds": 0}],
        },
    )
    eid = draft.entry.id
    svc.publish_draft(ALICE, eid)
    svc.set_related(ALICE, eid, [])
    svc.unpublish(ALICE, eid)
    svc.republish(ALICE, eid)

    actions = [e.action for e in world.audit.events if e.subject_id == eid]
    assert actions == [
        "knowledge.draft.create",
        "knowledge.publish",
        "knowledge.related",
        "knowledge.unpublish",
        "knowledge.republish",
    ]


def test_deleting_draft_removes_assets_blobs_and_frees_tenant_quota(tmp_path: Path) -> None:
    quota = len(PDF) + len(PNG) + 10
    w = build(tmp_path, "sqlite", limits=Limits(tenant_quota_bytes=quota))
    try:
        svc = w.service
        # Shared content on a published entry so we also verify deduplicated blob retention
        kept_scn = w.publish(ALICE)
        shared = upload(w, ALICE, kept_scn.entry.id, PDF, name="shared.pdf")
        assert shared.size == len(PDF)

        draft = svc.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA)
        did = draft.entry.id
        unique_img = upload(
            w, ALICE, did, PNG, kind="image", name="unique.png", declared="image/png"
        )
        assert w.store.tenant_bytes(ALICE.tenant) == len(PDF) + len(PNG)

        # Quota is now nearly full: another PNG upload is refused
        with pytest.raises(KnowledgeQuotaError):
            upload(w, ALICE, did, PNG, kind="image", name="over.png", declared="image/png")

        # Deleting a published entry is refused
        with pytest.raises(EntryStateError) as pub_del:
            svc.delete_draft(ALICE, kept_scn.entry.id)
        assert pub_del.value.code == "entry_not_draft"

        # Deleting the draft removes its unique asset & blob, keeps the shared blob, and frees quota
        svc.delete_draft(ALICE, did)
        with pytest.raises(EntryNotFoundError):
            svc.get(ALICE, did)
        assert w.store.tenant_bytes(ALICE.tenant) == len(PDF)
        assert len(_blobs(w)) == 1 and _staged(w) == []
        # Shared PDF on kept_scn still reads and verifies
        with svc.open_asset(ALICE, kept_scn.entry.id, shared.id).handle as h:
            assert h.read() == PDF
        # Freed quota allows uploading again on a new draft
        draft2 = svc.create_draft(ALICE, kind=KnowledgeKind.VIDEO_DEMO, metadata=METADATA)
        upload(
            w,
            ALICE,
            draft2.entry.id,
            PNG,
            kind="image",
            name="poster.png",
            declared="image/png",
        )
        assert "knowledge.draft.delete" in w.actions()
        _ = (unique_img, UploadRejectedError)
    finally:
        close = getattr(w.store, "close", None)
        if close:
            close()
