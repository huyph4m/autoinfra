"""WireGuard and OpenVPN backends: render configuration text, nothing else.

A backend turns an :class:`AccessGrant` into the client config and the matching gateway-side
peer stanza. It never touches an interface and never runs ``wg`` or ``openvpn``. Private
key material does not exist here: where a key belongs the text carries the grant's
``secret://`` reference, which the delivery service substitutes at the last hop.

Both backends emit the grant's allowed routes and nothing else:

* WireGuard: ``AllowedIPs`` is the exact route list (so no ``0.0.0.0/0``), and the server
  peer's ``AllowedIPs`` is the client's single address (source-address validation).
* OpenVPN: ``route-nopull`` plus one ``route`` per allowed prefix, and ``redirect-gateway``
  pushes are filtered out; the server-side client-config stanza resets pushes and pushes
  only the same routes.
"""

from __future__ import annotations

import ipaddress
from typing import Protocol

from cyberrange.access.models import AccessGrant, GatewaySettings
from cyberrange.domain import VpnProtocol, utc_iso


class VpnBackend(Protocol):
    protocol: VpnProtocol

    def filename(self, grant: AccessGrant) -> str: ...

    def render_client(self, grant: AccessGrant, gateway: GatewaySettings) -> str: ...

    def render_server(self, grant: AccessGrant, gateway: GatewaySettings) -> str: ...


def _header(grant: AccessGrant) -> list[str]:
    return [
        f"# cyberrange access grant {grant.id}",
        f"# reservation {grant.reservation_id} tenant {grant.tenant} identity {grant.identity}",
        f"# expires {utc_iso(grant.expires_at)}",
        "# private key material is never written here: refs are substituted at delivery",
    ]


class WireGuardBackend:
    protocol = VpnProtocol.WIREGUARD

    def filename(self, grant: AccessGrant) -> str:
        return f"{grant.id}-wg.conf"

    def render_client(self, grant: AccessGrant, gateway: GatewaySettings) -> str:
        lines = [
            *_header(grant),
            "[Interface]",
            f"PrivateKey = {grant.private_key_ref}",
            f"Address = {grant.client_address}",
        ]
        if grant.dns:
            lines.append("DNS = " + ", ".join(grant.dns))
        lines += [
            f"MTU = {grant.mtu}",
            "",
            "[Peer]",
            f"PublicKey = {gateway.server_public_key}",
        ]
        if grant.psk_ref is not None:
            lines.append(f"PresharedKey = {grant.psk_ref}")
        lines += [
            f"Endpoint = {gateway.endpoint}",
            "AllowedIPs = " + ", ".join(grant.route_prefixes),
            "PersistentKeepalive = 25",
            "",
        ]
        return "\n".join(lines)

    def render_server(self, grant: AccessGrant, gateway: GatewaySettings) -> str:
        lines = [
            *_header(grant),
            "[Peer]",
            f"# identity {grant.identity}; one peer per identity, never shared",
            f"PublicKey = {grant.public_key}",
        ]
        if grant.psk_ref is not None:
            lines.append(f"PresharedKey = {grant.psk_ref}")
        lines += [
            f"# source-address validation: only {grant.client_address} is accepted from this peer",
            f"AllowedIPs = {grant.client_address}",
            f"# bandwidth limit {grant.bandwidth_limit_mbps} Mbit/s (shaped at the gateway)",
            "",
        ]
        return "\n".join(lines)


def _openvpn_route(prefix: str) -> str:
    net = ipaddress.ip_network(prefix)
    if net.version == 4:
        return f"route {net.network_address} {net.netmask}"
    return f"route-ipv6 {net}"


class OpenVpnBackend:
    protocol = VpnProtocol.OPENVPN

    def filename(self, grant: AccessGrant) -> str:
        return f"{grant.id}.ovpn"

    def render_client(self, grant: AccessGrant, gateway: GatewaySettings) -> str:
        host, _, port = gateway.endpoint.rpartition(":")
        lines = [
            *_header(grant),
            "client",
            "dev tun",
            "proto udp",
            f"remote {host} {port}",
            "nobind",
            "persist-tun",
            f"tun-mtu {grant.mtu}",
            "remote-cert-tls server",
            f"verify-x509-name {gateway.server_name} name",
            "route-nopull",
            'pull-filter ignore "redirect-gateway"',
            *(_openvpn_route(p) for p in grant.route_prefixes),
        ]
        if gateway.ca_ref is not None:
            lines.append(f"ca {gateway.ca_ref}")
        if grant.cert_ref is not None:
            lines.append(f"cert {grant.cert_ref}")
        lines.append(f"key {grant.private_key_ref}")
        if gateway.tls_crypt_ref is not None:
            lines.append(f"tls-crypt {gateway.tls_crypt_ref}")
        lines.append("")
        return "\n".join(lines)

    def render_server(self, grant: AccessGrant, gateway: GatewaySettings) -> str:
        addr = ipaddress.ip_interface(grant.client_address)
        lines = [
            *_header(grant),
            f"# client-config-dir entry for certificate name {grant.id}",
            f"# source-address validation: only {grant.client_address} is accepted from this peer",
            f"ifconfig-push {addr.ip} 255.255.255.255"
            if addr.version == 4
            else f"ifconfig-ipv6-push {grant.client_address}",
            "push-reset",
            *(f'push "{_openvpn_route(p)}"' for p in grant.route_prefixes),
            f"# bandwidth limit {grant.bandwidth_limit_mbps} Mbit/s (shaped at the gateway)",
            "",
        ]
        return "\n".join(lines)


def default_backends() -> dict[VpnProtocol, VpnBackend]:
    return {VpnProtocol.WIREGUARD: WireGuardBackend(), VpnProtocol.OPENVPN: OpenVpnBackend()}
