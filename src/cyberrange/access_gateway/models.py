"""Models of the gateway protocol: what the platform asks the management agent to hold and
what it reads back. All frozen; public keys are public, private keys never appear here."""

from __future__ import annotations

import ipaddress
from typing import Annotated

from pydantic import Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.access.keys import PublicKeyText
from cyberrange.access.models import Prefix, canonical_prefix
from cyberrange.domain import DomainModel, UtcDatetime
from cyberrange.policy import EgressContext, EgressSettings, prefix_problems

LABEL_PREFIX = "cyberrange:"
"""Every peer the platform creates carries a label with this prefix. The label alone never
authorises removing a peer: the agent must also report it as ``managed`` (created through
its API)."""

PeerLabel = Annotated[str, StringConstraints(max_length=200)]
SpecLabel = Annotated[
    str, StringConstraints(pattern=r"^cyberrange:[A-Za-z0-9][A-Za-z0-9_.:-]{0,160}$")
]

_DEFAULTS = EgressSettings()


def route_problems(prefix: str) -> list[str]:
    """Why ``prefix`` may never be a peer route: default route, over-broad, reserved."""
    net = ipaddress.ip_network(prefix)
    found = prefix_problems(net, _DEFAULTS, EgressContext(tenant="none"))
    return sorted({code for code, _ in found})


class PeerSpec(DomainModel):
    """What the platform asks the gateway to hold for one grant: one peer, exact routes."""

    public_key: PublicKeyText
    client_address: Prefix
    """The peer's one tunnel address (``/32`` or ``/128``): source-address validation."""
    routes: tuple[Prefix, ...] = Field(min_length=1, max_length=256)
    label: SpecLabel
    bandwidth_mbps: Annotated[int, Field(ge=1, le=10_000)] | None = None

    @field_validator("routes")
    @classmethod
    def _routes(cls, routes: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(routes)) != len(routes):
            raise PydanticCustomError("duplicate_route", "routes must be unique")
        for route in routes:
            if route_problems(route):
                raise PydanticCustomError(
                    "route_not_allowed",
                    "a peer route may not be a default, broad or reserved prefix",
                )
        return tuple(sorted(routes))

    @model_validator(mode="after")
    def _host_address(self) -> PeerSpec:
        net = ipaddress.ip_network(self.client_address)
        if net.prefixlen != net.max_prefixlen:
            raise PydanticCustomError("client_address_not_host", "a client address is one host")
        return self


class GatewayPeer(DomainModel):
    """One peer as the gateway reports it, with its live session state."""

    public_key: PublicKeyText
    client_address: Prefix
    routes: tuple[Prefix, ...] = ()
    label: PeerLabel = ""
    managed: bool = False
    """True only for peers created through the agent's management API (by this platform);
    the agent sets it, a request cannot."""
    bandwidth_mbps: int | None = None
    last_handshake: UtcDatetime | None = None
    connected_since: UtcDatetime | None = None
    rx_bytes: Annotated[int, Field(ge=0)] = 0
    tx_bytes: Annotated[int, Field(ge=0)] = 0
    remote_endpoint: Annotated[str, StringConstraints(max_length=100)] | None = None

    @field_validator("routes")
    @classmethod
    def _sorted(cls, routes: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(canonical_prefix(r) for r in routes))

    @property
    def created_by_platform(self) -> bool:
        return self.managed and self.label.startswith(LABEL_PREFIX)

    def matches(self, spec: PeerSpec) -> bool:
        return (
            self.public_key == spec.public_key
            and self.client_address == spec.client_address
            and self.routes == spec.routes
            and self.label == spec.label
        )


class GatewayHealth(DomainModel):
    """The agent's answer to a health request."""

    healthy: bool
    interface: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,15}$")] = "wg0"
    peers: Annotated[int, Field(ge=0)] = 0
