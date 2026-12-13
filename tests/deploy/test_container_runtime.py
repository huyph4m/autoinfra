"""T58 criterion 3 (opt-in): build the image, start it with documented settings only, sign in.

Skipped unless a container runtime (``docker`` or ``podman``) is on PATH **and**
``CYBERRANGE_RUN_CONTAINER_TESTS=1``. Run with ``pytest -m container tests/deploy``.

The browser sign-in against the running container is the frontend suite's job
(``frontend/e2e``, ``PLAYWRIGHT_BASE_URL`` pointed at the container); this suite proves the
image builds, hardens, becomes ready and accepts a real session sign-in over HTTP.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator

import pytest

from .conftest import DEPLOY, ROOT

pytestmark = pytest.mark.container

RUNTIME = shutil.which("docker") or shutil.which("podman")
ENABLED = os.environ.get("CYBERRANGE_RUN_CONTAINER_TESTS") == "1"
PASSWORD = "Correct-Horse-9-Battery"

if not (RUNTIME and ENABLED):
    pytest.skip(
        "container tests need docker/podman and CYBERRANGE_RUN_CONTAINER_TESTS=1",
        allow_module_level=True,
    )

assert RUNTIME is not None


def _run(*args: str, check: bool = True, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    assert RUNTIME is not None
    return subprocess.run(
        [RUNTIME, *args], capture_output=True, text=True, timeout=timeout, check=check
    )


@pytest.fixture(scope="module")
def image() -> Iterator[str]:
    tag = f"cyberrange-t58:{uuid.uuid4().hex[:8]}"
    _run("build", "-f", str(DEPLOY / "Dockerfile"), "-t", tag, str(ROOT))
    yield tag
    _run("rmi", "-f", tag, check=False)


@pytest.fixture
def running(image: str) -> Iterator[tuple[str, int]]:
    name = f"cr-t58-{uuid.uuid4().hex[:8]}"
    volumes = [f"{name}-data", f"{name}-knowledge", f"{name}-iac"]
    for volume in volumes:
        _run("volume", "create", volume)
    _run(
        "run", "-d", "--name", name,
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
        "--tmpfs", "/tmp",
        "-p", "127.0.0.1::8000",
        "-v", f"{volumes[0]}:/var/lib/cyberrange",
        "-v", f"{volumes[1]}:/var/lib/cyberrange-knowledge",
        "-v", f"{volumes[2]}:/var/lib/cyberrange/iac-state",
        "-e", "CYBERRANGE_STORAGE=sqlite",
        "-e", "CYBERRANGE_DATA_DIR=/var/lib/cyberrange",
        "-e", "CYBERRANGE_KNOWLEDGE_DIR=/var/lib/cyberrange-knowledge",
        "-e", "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN=root",
        "-e", "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT=acme",
        "-e", "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF=secret://bootstrap/admin",
        "-e", f"CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD={PASSWORD}",
        image,
    )  # fmt: skip
    try:
        mapping = _run("port", name, "8000/tcp").stdout.split()[-1]
        yield name, int(mapping.rsplit(":", 1)[1])
    finally:
        _run("rm", "-f", name, check=False)
        for volume in volumes:
            _run("volume", "rm", "-f", volume, check=False)


def _wait_ready(port: int, name: str, seconds: int = 90) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=2):
                return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            time.sleep(1)
    pytest.fail(f"container not ready; logs:\n{_run('logs', name, check=False).stderr}")


def test_the_container_becomes_ready_runs_non_root_and_accepts_a_sign_in(
    running: tuple[str, int],
) -> None:
    name, port = running
    _wait_ready(port, name)
    assert _run("exec", name, "id", "-u").stdout.strip() == "10001"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1/auth/sign-in",
        data=json.dumps({"login": "root", "password": PASSWORD, "delivery": "bearer"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 200
        assert json.loads(response.read())["user"]["login"] == "root"
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as page:
        assert page.status == 200  # the built single-page application is served


def test_the_root_filesystem_is_read_only(running: tuple[str, int]) -> None:
    name, port = running
    _wait_ready(port, name)
    probe = _run("exec", name, "sh", "-c", "touch /app/x 2>&1; echo $?", check=False)
    assert probe.stdout.strip().splitlines()[-1] != "0"
    written = _run("exec", name, "sh", "-c", "touch /var/lib/cyberrange/ok && echo yes")
    assert written.stdout.strip() == "yes"


def test_a_bad_configuration_stops_the_container_at_once(image: str) -> None:
    done = _run("run", "--rm", "-e", "CYBERRANGE_STORAGE=sqlite", image, check=False, timeout=120)
    assert done.returncode == 78
    assert "needs data_dir" in done.stderr
