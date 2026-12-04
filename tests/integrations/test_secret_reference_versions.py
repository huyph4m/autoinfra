"""Carried from the T46 review (finding 8): ``name`` at version 2 and ``name/v2`` at version 1
would share one store key, so a final ``v<n>`` segment is refused."""

from __future__ import annotations

from cyberrange.connections import secret_variable
from cyberrange.connections.secrets import reference_segments
from cyberrange.domain import SecretRef


def _ref(path: str) -> SecretRef:
    return SecretRef.parse({"ref": f"secret://{path}"})


def test_a_final_version_like_segment_is_refused_so_versions_cannot_alias() -> None:
    plain, alias = _ref("tenants/acme/vc1"), _ref("tenants/acme/vc1/v2")
    assert secret_variable(plain, 2) == secret_variable(alias, 1)  # the collision it prevents
    assert reference_segments(plain) is not None
    assert reference_segments(alias) is None
    for refused in ("v1", "v2", "v10", "v007"):
        assert reference_segments(_ref(f"tenants/acme/{refused}")) is None
    for accepted in ("v", "vc1", "v2x", "xv2", "version2"):
        assert reference_segments(_ref(f"tenants/acme/{accepted}")) is not None
    assert reference_segments(_ref("tenants/acme/v2/name")) is not None  # only the last counts
