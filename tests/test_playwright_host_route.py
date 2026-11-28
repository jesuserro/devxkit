"""Container-to-host route selection for the Playwright facade."""

import pytest

from devxkit.playwright.host_route import resolve_container_host_route


def test_wsl_route_uses_wsl_outbound_address() -> None:
    route = resolve_container_host_route(
        is_wsl=True,
        address_resolver=lambda: "172.31.189.94",
    )

    assert route.address == "172.31.189.94"
    assert route.strategy == "wsl_outbound_ipv4"
    assert route.docker_arg == "--add-host=hostmachine:172.31.189.94"


def test_non_wsl_route_uses_docker_host_gateway() -> None:
    route = resolve_container_host_route(is_wsl=False)

    assert route.address == "host-gateway"
    assert route.strategy == "docker_host_gateway"
    assert route.docker_arg == "--add-host=hostmachine:host-gateway"


def test_wsl_route_fails_with_actionable_diagnostic_when_address_is_unavailable() -> None:
    def fail() -> str:
        raise OSError("no route")

    with pytest.raises(RuntimeError, match="WSL address"):
        resolve_container_host_route(is_wsl=True, address_resolver=fail)
