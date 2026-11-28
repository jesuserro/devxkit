"""URL parsing and Docker-facing rewrite helpers."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

from . import HOST_ALIAS

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"})


@dataclass(frozen=True)
class ParsedTarget:
    """Normalized local target URL for Playwright reachability planning."""

    original: str
    scheme: str
    host: str
    port: int
    path: str
    query: str
    fragment: str
    is_loopback: bool

    @property
    def local_url(self) -> str:
        return _compose(self.scheme, self.host, self.port, self.path, self.query, self.fragment)

    def docker_url_for_port(self, port: int, *, host: str = HOST_ALIAS) -> str:
        return _compose(self.scheme, host, port, self.path, self.query, self.fragment)


def is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower().strip("[]")
    return normalized in _LOOPBACK_HOSTS


def parse_target_url(raw: str) -> ParsedTarget:
    text = raw.strip()
    if not text:
        raise ValueError("URL must not be empty")

    parsed = urlparse(text if "://" in text else f"http://{text}")
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"unsupported URL scheme: {parsed.scheme or '(none)'}")
    if not parsed.hostname:
        raise ValueError("URL must include a hostname")

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80

    host = parsed.hostname
    return ParsedTarget(
        original=text,
        scheme=parsed.scheme,
        host=host,
        port=port,
        path=parsed.path or "/",
        query=parsed.query,
        fragment=parsed.fragment,
        is_loopback=is_loopback_host(host),
    )


def _compose(
    scheme: str,
    host: str,
    port: int,
    path: str,
    query: str,
    fragment: str,
) -> str:
    netloc = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
    return urlunparse((scheme, netloc, path or "/", "", query, fragment))
