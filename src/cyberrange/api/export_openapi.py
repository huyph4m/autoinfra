"""Export the OpenAPI document to ``docs/openapi.json`` (task T16 acceptance 6).

``python -m cyberrange.api.export_openapi``         rewrite ``docs/openapi.json``
``python -m cyberrange.api.export_openapi --check`` exit 1 if the file is stale

The document is generated from the app with the test-header identity (the MVP identity
scheme) over in-memory storage, with fixed time and IDs, so it is deterministic. A test
(``tests/api/test_openapi.py``) runs the same comparison and fails when the file is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from cyberrange.api.settings import Settings

OPENAPI_PATH = Path(__file__).resolve().parents[3] / "docs" / "openapi.json"


def openapi_document() -> dict[str, Any]:
    """The OpenAPI schema of the application as shipped (deterministic)."""
    from cyberrange.api.app import create_app
    from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory

    app = create_app(
        Settings(identity="test_headers", job_executor="inline"),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    try:
        schema: dict[str, Any] = app.openapi()
    finally:
        app.state.services.close()
    return schema


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    text = render(openapi_document())
    if args == ["--check"]:
        current = OPENAPI_PATH.read_text(encoding="utf-8") if OPENAPI_PATH.exists() else ""
        if current != text:
            print(f"{OPENAPI_PATH} is stale; run: python -m cyberrange.api.export_openapi")
            return 1
        print(f"{OPENAPI_PATH} is up to date")
        return 0
    if args:
        print("usage: python -m cyberrange.api.export_openapi [--check]")
        return 2
    OPENAPI_PATH.parent.mkdir(parents=True, exist_ok=True)
    OPENAPI_PATH.write_text(text, encoding="utf-8")
    print(f"wrote {OPENAPI_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
