"""T55 acceptance 4: a demo script round-trips as Markdown with version history and is rendered
without executing embedded HTML or script."""

from __future__ import annotations

import re

import pytest

from cyberrange.domain import DomainValidationError
from cyberrange.knowledge import ContentTooLargeError, EntryVersionConflictError

from .conftest import ALICE, SCRIPT, World

INJECTED = (
    "# Demo\n\n<script>alert('x')</script>\n\n[click](javascript:alert(1))\n\n"
    "[ok](https://example.org/doc)\n\n<img src=x onerror=alert(1)>\n"
)


def test_a_script_round_trips_exactly_as_saved(world: World) -> None:
    detail = world.publish(ALICE, script=None)
    assert detail.script is None
    text = SCRIPT + "\r\n\ttabs\tand unicode: Grüße ✓\n"
    saved = world.service.set_script(ALICE, detail.entry.id, text, change_note="first draft")
    assert saved.script is not None and saved.script.markdown == text
    assert world.service.script(ALICE, detail.entry.id).markdown == text


def test_saving_builds_a_version_history_and_identical_text_changes_nothing(world: World) -> None:
    eid = world.publish(ALICE, script="# one").entry.id
    world.service.set_script(ALICE, eid, "# two", change_note="second")
    world.service.set_script(ALICE, eid, "# two", change_note="no change")
    world.service.set_script(ALICE, eid, "# three", change_note="third")
    history = world.service.scripts(ALICE, eid)
    assert [(s.number, s.markdown) for s in history] == [(1, "# one"), (2, "# two"), (3, "# three")]
    assert [s.change_note for s in history][1:] == ["second", "third"]
    assert all(s.author == "alice" and s.digest.startswith("sha256:") for s in history)
    assert world.service.script(ALICE, eid, 2).markdown == "# two"
    assert world.service.script(ALICE, eid).number == 3
    with pytest.raises(Exception, match="not found"):
        world.service.script(ALICE, eid, 9)


def test_a_stale_save_is_a_conflict_naming_the_live_version(world: World) -> None:
    eid = world.publish(ALICE, script="# one").entry.id
    world.service.set_script(ALICE, eid, "# two", expected_version=1)
    with pytest.raises(EntryVersionConflictError) as err:
        world.service.set_script(ALICE, eid, "# other", expected_version=1)
    assert err.value.details["current_script_version"] == 2
    assert world.service.script(ALICE, eid).markdown == "# two"


def test_embedded_html_script_and_javascript_links_are_not_executable_when_rendered(
    world: World,
) -> None:
    eid = world.publish(ALICE, script=INJECTED).entry.id
    script = world.service.script(ALICE, eid)
    assert script.markdown == INJECTED  # stored as written (it is data)
    html = world.service.render(script)
    assert "<script" not in html.lower() and "<img" not in html.lower()
    assert "&lt;script&gt;" in html
    assert not re.search(r"href=\"?javascript", html, re.I)
    assert 'href="https://example.org/doc"' in html


def test_a_script_over_the_limit_is_refused_before_anything_else(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(ContentTooLargeError) as err:
        world.service.set_script(ALICE, eid, "x" * (256 * 1024 + 1))
    assert err.value.code == "script_too_large"
    with pytest.raises(ContentTooLargeError):  # multi-byte: the limit is on bytes
        world.service.set_script(ALICE, eid, "é" * (128 * 1024 + 1))
    assert world.service.script(ALICE, eid).markdown == SCRIPT


@pytest.mark.parametrize("bad", ["a\x00b", "bell\x07", "key AKIAABCDEFGHIJKLMNOP"])
def test_control_characters_and_credentials_are_refused(world: World, bad: str) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(DomainValidationError) as err:
        world.service.set_script(ALICE, eid, bad)
    assert err.value.code == "script_invalid"
    assert bad not in str(err.value) + repr(err.value.details)


def test_the_initial_script_goes_through_the_same_checks(world: World) -> None:
    sid = world.approved()
    with pytest.raises(ContentTooLargeError):
        world.service.publish(
            ALICE,
            scenario_id=sid,
            metadata={"title": "t", "category": "c"},
            script_markdown="x" * 300_000,
        )
    assert world.service.list(ALICE) == ()
