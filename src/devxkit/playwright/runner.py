"""Orchestrate playwright-docker with resolved networking and optional bridge."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass

from . import BASE_URL_ENV, HOST_ALIAS
from .bridge import BridgeInfo, loopback_bridge, port_is_listening
from .env import ToolingStatus, inspect_tooling
from .extra_args import merge_playwright_extra_args, split_extra_args
from .host_route import ContainerHostRoute, resolve_container_host_route
from .probe import ProbeResult, Reachability, probe_docker_http, probe_http
from .urls import ParsedTarget, parse_target_url

CommandRunner = Callable[[Sequence[str], Mapping[str, str]], int]
ContainerProbe = Callable[..., ProbeResult]


@dataclass(frozen=True)
class RunPlan:
    local_url: str
    docker_url: str
    bridge: BridgeInfo | None
    extra_args: str
    playwright_docker: str
    argv: list[str]
    host_route: ContainerHostRoute


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    plan: RunPlan
    cleanup_ok: bool
    bridge_port_closed: bool | None


def default_command_runner(argv: Sequence[str], env: Mapping[str, str]) -> int:
    """Run argv with shell=False and an explicit environment mapping."""
    merged = os.environ.copy()
    merged.update(env)
    completed = subprocess.run(list(argv), check=False, shell=False, env=merged)
    return completed.returncode


def build_run_env(extra_args: str, base_url: str) -> dict[str, str]:
    return {
        "PLAYWRIGHT_DOCKER_EXTRA_ARGS": extra_args,
        BASE_URL_ENV: base_url,
    }


def prepare_and_run(
    *,
    url: str,
    playwright_argv: Sequence[str],
    tooling: ToolingStatus | None = None,
    existing_extra_args: str | None = None,
    command_runner: CommandRunner | None = None,
    require_host_up: bool = True,
    bind_hosts: list[str] | None = None,
    on_plan: Callable[[RunPlan], None] | None = None,
    host_route: ContainerHostRoute | None = None,
    probe_container: bool = True,
    container_probe_fn: ContainerProbe | None = None,
) -> RunResult:
    if not playwright_argv:
        raise ValueError("playwright command argv must not be empty")

    status = tooling or inspect_tooling()
    if not status.docker_ok:
        raise RuntimeError("Docker is not available; start Docker Desktop or install Docker")
    if not status.playwright_docker_ok or not status.playwright_docker_path:
        raise RuntimeError("playwright-docker is not available on PATH")

    target = parse_target_url(url)
    selected_route = host_route or resolve_container_host_route(is_wsl=status.is_wsl)
    if require_host_up:
        host_probe = probe_http(target.local_url)
        if host_probe.status is not Reachability.OK:
            raise RuntimeError(
                f"local URL is not reachable ({host_probe.detail}); "
                "start the service on the local URL before running Playwright"
            )

    runner = command_runner or default_command_runner
    prior = (
        existing_extra_args
        if existing_extra_args is not None
        else os.environ.get("PLAYWRIGHT_DOCKER_EXTRA_ARGS")
    )

    bridge_cm = (
        loopback_bridge(target_host=target.host, target_port=target.port, bind_hosts=bind_hosts)
        if target.is_loopback
        else nullcontext(None)
    )

    plan: RunPlan | None = None
    exit_code = 1
    bridge_snapshot: BridgeInfo | None = None

    with bridge_cm as bridge:
        bridge_snapshot = bridge
        _docker_url, extra, plan = _plan_for_execution(
            target=target,
            bridge=bridge,
            prior_extra_args=prior,
            playwright_docker=status.playwright_docker_path,
            playwright_argv=playwright_argv,
            host_route=selected_route,
        )
        if on_plan is not None:
            on_plan(plan)
        if probe_container:
            probe_fn = container_probe_fn or probe_docker_http
            probe_result = probe_fn(
                docker_bin=status.docker_path or "docker",
                url=plan.docker_url,
                extra_docker_args=split_extra_args(plan.extra_args),
            )
            if probe_result.status is not Reachability.OK:
                raise RuntimeError(
                    "Docker container cannot reach the local application through "
                    f"{selected_route.strategy} ({probe_result.detail or 'probe failed'}). "
                    "The host URL is reachable; verify Docker Desktop WSL integration and "
                    "the container host route."
                )
        env = build_run_env(extra, plan.docker_url)
        argv = [status.playwright_docker_path, *playwright_argv]
        exit_code = runner(argv, env)

    bridge_port_closed = _bridge_closed(bridge_snapshot) if bridge_snapshot is not None else None
    assert plan is not None
    return RunResult(
        exit_code=exit_code,
        plan=plan,
        cleanup_ok=True,
        bridge_port_closed=bridge_port_closed,
    )


def _bridge_closed(bridge: BridgeInfo) -> bool:
    hosts = ["127.0.0.1"]
    if bridge.bind_host not in {"0.0.0.0", "127.0.0.1"}:
        hosts.append(bridge.bind_host)
    return not any(port_is_listening(host, bridge.listen_port) for host in hosts)


def _plan_for_execution(
    *,
    target: ParsedTarget,
    bridge: BridgeInfo | None,
    prior_extra_args: str | None,
    playwright_docker: str,
    playwright_argv: Sequence[str],
    host_route: ContainerHostRoute,
) -> tuple[str, str, RunPlan]:
    if bridge is not None:
        docker_url = target.docker_url_for_port(bridge.listen_port, host=HOST_ALIAS)
    else:
        docker_url = target.docker_url_for_port(target.port, host=HOST_ALIAS)

    extra = merge_playwright_extra_args(
        prior_extra_args,
        base_url=docker_url,
        host_mapping_arg=host_route.docker_arg,
    )
    plan = RunPlan(
        local_url=target.local_url,
        docker_url=docker_url,
        bridge=bridge,
        extra_args=extra,
        playwright_docker=playwright_docker,
        argv=list(playwright_argv),
        host_route=host_route,
    )
    return docker_url, extra, plan


def format_run_preamble(plan: RunPlan) -> str:
    lines = [
        f"Local URL:              {plan.local_url}",
        f"Docker-reachable URL:   {plan.docker_url}",
        f"PLAYWRIGHT_BASE_URL:    {plan.docker_url}",
        f"EXTRA_ARGS:             {plan.extra_args}",
        f"Container host route:   {plan.host_route.strategy} ({plan.host_route.address})",
    ]
    if plan.bridge is not None:
        lines.append(
            f"Loopback bridge:        {plan.bridge.bind_host}:{plan.bridge.listen_port} "
            f"→ {plan.bridge.target_host}:{plan.bridge.target_port}"
        )
    else:
        lines.append("Loopback bridge:        not_needed")
    return "\n".join(lines)
