"""Exact-signature Taplo noise classification (informational only)."""

from __future__ import annotations

from devxkit.serena_taplo import (
    HARMLESS_TAPLO_SIGNATURES,
    classify_taplo_log_line,
    taplo_init_completed,
)


def test_known_schemastore_and_workspace_configuration_are_informational() -> None:
    samples = (
        "ERROR taplo:initialize: failed to fetch catalog error=error decoding "
        "response body: data did not match any variant of untagged enum SchemaCatalog",
        "ERROR taplo:initialize: failed to add schemas from catalog error=error "
        "decoding response body: data did not match any variant of untagged enum "
        "SchemaCatalog self.root=file:///home/example/dotfiles",
        "ERROR taplo:update_configuration: failed to fetch configuration "
        "error=invalid configuration response",
        "RPC error (-32601): method 'workspace/configuration' not handled on client.",
    )
    for line in samples:
        assert classify_taplo_log_line(line) == "informational"


def test_genuine_startup_failures_remain_unknown() -> None:
    failures = (
        "ERROR taplo: failed to start language server process",
        "FATAL taplo binary not found",
        "Taplo server crashed during initialize",
        "ERROR solidlsp: language server exited with code 1",
    )
    for line in failures:
        assert classify_taplo_log_line(line) == "unknown"


def test_init_complete_signature_is_bounded() -> None:
    log = "ERROR taplo: failed to fetch catalog\nINFO Taplo server initialization complete\n"
    assert taplo_init_completed(log) is True
    assert taplo_init_completed("Taplo still starting") is False
    assert HARMLESS_TAPLO_SIGNATURES  # contract: exact signatures are documented in code
