"""Unit tests for Playwright URL parsing."""

import pytest

from devxkit.playwright.urls import is_loopback_host, parse_target_url


def test_parse_loopback_url() -> None:
    target = parse_target_url("http://127.0.0.1:8000/health")
    assert target.host == "127.0.0.1"
    assert target.port == 8000
    assert target.is_loopback is True
    assert target.path == "/health"
    assert target.docker_url_for_port(18000).startswith("http://hostmachine:18000")


def test_parse_localhost_is_loopback() -> None:
    assert parse_target_url("http://localhost:3000").is_loopback is True


def test_parse_lan_host_not_loopback() -> None:
    target = parse_target_url("http://192.168.1.10:8080")
    assert target.is_loopback is False
    assert target.docker_url_for_port(8080) == "http://hostmachine:8080/"


def test_parse_rejects_empty() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_target_url("  ")


def test_parse_default_http_port() -> None:
    target = parse_target_url("http://127.0.0.1")
    assert target.port == 80


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("localhost", True),
        ("::1", True),
        ("10.0.0.2", False),
        ("hostmachine", False),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected
