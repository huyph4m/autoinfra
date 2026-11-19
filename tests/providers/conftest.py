"""Shared fixtures for the ESXi provider tests.

The autouse ``no_vds_mutation`` guard enforces acceptance criterion 3's standing
invariant: across every test, no :class:`FakeVSphereClient` ever records a call that
creates, reconfigures, or removes a distributed switch or its uplinks. The guard wraps the
fake's constructor so it sees every client any test builds, however it is built.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from cyberrange.providers.esxi import client as client_module


@pytest.fixture(autouse=True)
def no_vds_mutation(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    built: list[client_module.FakeVSphereClient] = []
    original_init = client_module.FakeVSphereClient.__init__

    def tracking_init(
        self: client_module.FakeVSphereClient, *args: object, **kwargs: object
    ) -> None:
        original_init(self, *args, **kwargs)  # type: ignore[arg-type]
        built.append(self)

    monkeypatch.setattr(client_module.FakeVSphereClient, "__init__", tracking_init)
    yield
    for fake in built:
        assert fake.vds_mutations() == (), (
            f"a VDS or uplink mutation was recorded: {fake.vds_mutations()}"
        )
