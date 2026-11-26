"""Shipped templates compile against the sample inventories (T10 compiler).

All five templates compile on the mock sample site. On the ESXi sample they compile too:
the templates use no container nodes and no routed links (both rejected at compile time
on ESXi, T20); routed DUT mode is expressed with ``inline_forwarding`` links.
"""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.catalog import TemplateCatalog
from cyberrange.compiler import CompilationError

from .conftest import TENANT, approved_revision, compile_env, template_ids, window

CASES: list[tuple[str, dict[str, Any]]] = [
    ("trainee-sandbox", {}),
    ("trainee-sandbox", {"cohort_size": 1}),
    ("inline-dut", {}),
    ("inline-dut", {"dut_class": "ngfw", "dut_mode": "transparent"}),
    ("passive-ids", {}),
    ("edr", {}),
    ("edr", {"endpoint_count": 1}),
    ("database-firewall", {}),
    ("database-firewall", {"deployment_mode": "proxy"}),
]


def test_every_shipped_template_is_covered_by_a_compile_case() -> None:
    assert {t for t, _ in CASES} == set(template_ids())


@pytest.mark.parametrize("kind", ["mock", "esxi"])
@pytest.mark.parametrize(("template_id", "variables"), CASES)
def test_template_compiles_on_sample_inventory(
    templates: TemplateCatalog, kind: str, template_id: str, variables: dict[str, Any]
) -> None:
    topology, report = templates.instantiate_validated(template_id, variables, tenant=TENANT)
    assert not report.errors
    result = compile_env(kind).compile(
        approved_revision(topology, report), window=window(), actor="alice"
    )
    assert result.plan.steps
    assert result.reservation.is_held
    operations = {step.operation for step in result.plan.steps}
    assert "compute.container.create" not in operations
    assert "network.route.add" not in operations


def test_a_container_component_compiles_on_mock_but_not_on_esxi(
    templates: TemplateCatalog,
) -> None:
    """The catalog offers a container component for the palette; the templates avoid it
    because the ESXi adapters reject container nodes at compile time."""
    from cyberrange.domain import Topology

    topology = Topology.parse(
        {
            "name": "ctr",
            "tenant": TENANT,
            "nodes": [
                {
                    "id": "app",
                    "type": "container",
                    "role": "application",
                    "component": "generic-container",
                    "image": {"name": "nginx", "version": "1.27", "kind": "container_image"},
                    "placement": {"vcpu": 1, "memory_mb": 1024, "storage_gb": 10},
                    "ports": [{"id": "p0"}],
                },
                {"id": "lan", "type": "network", "role": "forwarding", "ports": [{"id": "a"}]},
            ],
            "links": [{"id": "l", "type": "l2_segment", "endpoints": ["lan:a", "app:p0"]}],
        }
    )
    from cyberrange.topology import validate_topology

    report = validate_topology(topology, templates.components)
    compile_env("mock").compile(approved_revision(topology, report), window=window(), actor="a")
    with pytest.raises(CompilationError) as err:
        compile_env("esxi").compile(approved_revision(topology, report), window=window(), actor="a")
    assert err.value.code == "unsupported_operation"
