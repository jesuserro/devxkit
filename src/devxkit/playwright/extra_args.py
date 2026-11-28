"""PLAYWRIGHT_DOCKER_EXTRA_ARGS merge matching playwright-docker bash semantics."""

from __future__ import annotations

from . import BASE_URL_ENV, HOST_GATEWAY_ADD_HOST


def split_extra_args(value: str | None) -> list[str]:
    """Split like bash ``read -r -a arr <<<\"$value\"`` (IFS whitespace, no shell quotes)."""
    if value is None:
        return []
    stripped = value.strip()
    if not stripped:
        return []
    return stripped.split()


def join_extra_args(args: list[str]) -> str:
    return " ".join(args)


def has_hostmachine_gateway(args: list[str]) -> bool:
    return any(
        item == HOST_GATEWAY_ADD_HOST or item.startswith("--add-host=hostmachine:") for item in args
    )


def merge_playwright_extra_args(
    existing: str | None,
    *,
    base_url: str,
    ensure_host_gateway: bool = True,
    host_mapping_arg: str = HOST_GATEWAY_ADD_HOST,
) -> str:
    """Merge facade requirements into EXTRA_ARGS without duplicating host-gateway.

    Preserves prior tokens and their whitespace-split shape. Injects
    ``-e PLAYWRIGHT_BASE_URL=<base_url>`` as two tokens (docker run form).
    """
    tokens = split_extra_args(existing)

    if ensure_host_gateway:
        _strip_hostmachine_mappings(tokens)
        tokens.append(host_mapping_arg)

    _strip_base_url_env(tokens)
    tokens.extend(["-e", f"{BASE_URL_ENV}={base_url}"])
    return join_extra_args(tokens)


def _strip_base_url_env(tokens: list[str]) -> None:
    """Remove prior ``-e PLAYWRIGHT_BASE_URL=...`` pairs (or combined ``-e=...``)."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "-e" and i + 1 < len(tokens) and tokens[i + 1].startswith(f"{BASE_URL_ENV}="):
            del tokens[i : i + 2]
            continue
        if token.startswith(f"-e{BASE_URL_ENV}=") or token.startswith(f"-e={BASE_URL_ENV}="):
            del tokens[i]
            continue
        i += 1


def _strip_hostmachine_mappings(tokens: list[str]) -> None:
    """Remove existing hostmachine mappings so the facade owns the route."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if (
            token == "--add-host"
            and i + 1 < len(tokens)
            and tokens[i + 1].startswith("hostmachine:")
        ):
            del tokens[i : i + 2]
            continue
        if token.startswith("--add-host=hostmachine:"):
            del tokens[i]
            continue
        i += 1
