"""T35 item 5: the designer's frontend types list every monitor kind and behaviour the run
controller can emit (a drift guard, like ``tests/web/test_designer_contract.py``)."""

from __future__ import annotations

import re
from pathlib import Path

from cyberrange.runs import Behaviour, MonitorKind

TYPES_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "model" / "types.ts"


def _listed(name: str) -> list[str]:
    block = re.search(rf"export const {name} = \[(.*?)\] as const", TYPES_TS.read_text(), re.S)
    assert block, f"{name} is not exported by frontend/src/model/types.ts"
    return re.findall(r"'([a-z0-9_]+)'", block.group(1))


def test_the_frontend_lists_every_monitor_kind_including_evidence_store() -> None:
    listed = _listed("MONITOR_KINDS")
    assert "evidence_store" in listed
    assert sorted(listed) == sorted(k.value for k in MonitorKind)


def test_the_frontend_lists_every_monitor_behaviour() -> None:
    assert sorted(_listed("MONITOR_BEHAVIOURS")) == sorted(b.value for b in Behaviour)
