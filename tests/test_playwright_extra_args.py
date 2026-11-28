"""Tests for PLAYWRIGHT_DOCKER_EXTRA_ARGS merge semantics."""

from devxkit.playwright import HOST_GATEWAY_ADD_HOST
from devxkit.playwright.extra_args import (
    has_hostmachine_gateway,
    join_extra_args,
    merge_playwright_extra_args,
    split_extra_args,
)


def test_split_matches_bash_whitespace_semantics() -> None:
    assert split_extra_args(None) == []
    assert split_extra_args("") == []
    assert split_extra_args("  --network none  ") == ["--network", "none"]
    # No shell-quote unwrapping: quotes remain part of tokens if present in the value
    assert split_extra_args('--label name="my app"') == ["--label", 'name="my', 'app"']


def test_merge_adds_host_gateway_once() -> None:
    merged = merge_playwright_extra_args(None, base_url="http://hostmachine:9/")
    tokens = split_extra_args(merged)
    assert tokens.count(HOST_GATEWAY_ADD_HOST) == 1
    assert "-e" in tokens
    assert "PLAYWRIGHT_BASE_URL=http://hostmachine:9/" in tokens


def test_merge_preserves_prior_args_without_duplicating_gateway() -> None:
    prior = f"{HOST_GATEWAY_ADD_HOST} --network none"
    merged = merge_playwright_extra_args(prior, base_url="http://hostmachine:5/")
    tokens = split_extra_args(merged)
    assert tokens.count(HOST_GATEWAY_ADD_HOST) == 1
    assert "--network" in tokens
    assert "none" in tokens


def test_merge_replaces_existing_hostmachine_mapping_with_selected_route() -> None:
    merged = merge_playwright_extra_args(
        "--add-host=hostmachine:host-gateway --network bridge",
        base_url="http://hostmachine:4173/",
        host_mapping_arg="--add-host=hostmachine:172.31.189.94",
    )

    tokens = split_extra_args(merged)
    assert "--add-host=hostmachine:host-gateway" not in tokens
    assert tokens.count("--add-host=hostmachine:172.31.189.94") == 1
    assert "--network" in tokens
    assert "bridge" in tokens


def test_merge_replaces_prior_base_url_env() -> None:
    prior = "-e PLAYWRIGHT_BASE_URL=http://old:1"
    merged = merge_playwright_extra_args(prior, base_url="http://hostmachine:2/")
    tokens = split_extra_args(merged)
    assert tokens.count("PLAYWRIGHT_BASE_URL=http://old:1") == 0
    assert "PLAYWRIGHT_BASE_URL=http://hostmachine:2/" in tokens
    assert has_hostmachine_gateway(tokens)


def test_join_roundtrip() -> None:
    args = ["--add-host=hostmachine:host-gateway", "--network", "none"]
    assert split_extra_args(join_extra_args(args)) == args
