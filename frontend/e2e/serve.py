"""Start the real API (in-memory stores, NON-PRODUCTION header identity) serving the built
designer on 127.0.0.1:8765, for the Playwright tests. Mock provider only; nothing here talks to
real infrastructure."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import uvicorn

from cyberrange.api import create_app
from cyberrange.api.settings import Settings
from cyberrange.web import mount_designer

app = create_app(Settings(identity="test_headers", job_executor="inline"))
mount_designer(app)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
