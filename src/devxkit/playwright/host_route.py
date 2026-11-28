"""Resolve the container-to-host route owned by the Playwright facade."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass

from . import HOST_ALIAS


@dataclass(frozen=True, slots=True)
class ContainerHostRoute:
    address: str
    strategy: str

    @property
    def docker_arg(self) -> str:
        return f"--add-host={HOST_ALIAS}:{self.address}"


def detect_outbound_ipv4() -> str:
    """Return the local IPv4 selected for outbound traffic without sending data."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("1.1.1.1", 53))
        address = str(probe.getsockname()[0])
    finally:
        probe.close()

    parsed = ipaddress.ip_address(address)
    if parsed.version != 4 or parsed.is_loopback or parsed.is_unspecified:
        raise OSError(f"outbound route returned unusable address {address}")
    return address


def resolve_container_host_route(
    *,
    is_wsl: bool,
    address_resolver: Callable[[], str] = detect_outbound_ipv4,
) -> ContainerHostRoute:
    """Select a deterministic host alias mapping for the current environment.

    Docker Desktop's ``host-gateway`` traverses its Windows-side localhost
    forwarding layer. Newly opened ephemeral WSL ports are intermittently
    absent there, so loopback bridges use the WSL outbound address directly.
    """
    if not is_wsl:
        return ContainerHostRoute("host-gateway", "docker_host_gateway")

    try:
        address = address_resolver()
    except OSError as exc:
        raise RuntimeError(
            "unable to determine the WSL address for Docker host reachability; "
            "verify WSL networking and Docker Desktop integration"
        ) from exc
    return ContainerHostRoute(address, "wsl_outbound_ipv4")
