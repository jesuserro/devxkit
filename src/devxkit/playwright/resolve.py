"""Resolve / doctor planning — no ephemeral bridge materialization."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..output import render_json
from . import HOST_ALIAS
from .env import ToolingStatus, inspect_tooling
from .extra_args import has_hostmachine_gateway, split_extra_args
from .host_route import ContainerHostRoute, resolve_container_host_route
from .probe import Reachability, probe_http, probe_tcp
from .urls import parse_target_url


@dataclass(frozen=True)
class ResolveReport:
    local_url: str
    is_loopback: bool
    host_alias: str
    host_gateway_arg: str
    host_route_strategy: str
    bridge_required: bool
    docker_url_strategy: str
    docker_url_preview: str | None
    host_reachability: str
    docker_reachability: str
    notes: list[str] = field(default_factory=list)
    tooling: dict[str, object] = field(default_factory=dict)
    possible_cause: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def resolve_target(
    url: str,
    *,
    tooling: ToolingStatus | None = None,
    probe_host: bool = True,
    existing_extra_args: str | None = None,
    host_route: ContainerHostRoute | None = None,
) -> ResolveReport:
    """Describe how ``run`` will reach the target. Never allocates a bridge port."""
    target = parse_target_url(url)
    status = tooling or inspect_tooling()
    selected_route = host_route or resolve_container_host_route(is_wsl=status.is_wsl)
    notes: list[str] = []
    possible_cause: str | None = None

    host_reach = Reachability.SKIPPED
    if probe_host:
        http = probe_http(target.local_url)
        if http.status is Reachability.OK:
            host_reach = Reachability.OK
        else:
            tcp = probe_tcp(target.host, target.port)
            host_reach = tcp.status
            if host_reach is Reachability.FAIL:
                possible_cause = "service is not listening on the local URL"
                notes.append(f"host probe failed: {tcp.detail or http.detail}")

    if target.is_loopback:
        bridge_required = True
        docker_url_preview = None
        docker_url_strategy = (
            f"devxkit playwright run opens a temporary bridge and assigns "
            f"http://{HOST_ALIAS}:<ephemeral-port> dynamically"
        )
        notes.append(
            "loopback bind detected; Docker cannot reach 127.0.0.1 on the host without a bridge"
        )
        if host_reach is Reachability.OK:
            possible_cause = possible_cause or (
                "service is bound only to 127.0.0.1; run uses a temporary loopback bridge"
            )
    else:
        bridge_required = False
        docker_url_preview = target.docker_url_for_port(target.port)
        docker_url_strategy = f"rewrite host to {HOST_ALIAS} and inject {selected_route.docker_arg}"

    prior = split_extra_args(existing_extra_args)
    if has_hostmachine_gateway(prior):
        notes.append(
            "existing PLAYWRIGHT_DOCKER_EXTRA_ARGS includes a hostmachine mapping; "
            "run will replace it with the selected route"
        )
    else:
        notes.append(f"run will ensure {selected_route.docker_arg} exactly once")

    if not status.docker_ok:
        notes.append("docker binary not found on PATH")
        docker_reach = Reachability.FAIL
        possible_cause = possible_cause or "Docker is not available"
    elif not status.playwright_docker_ok:
        notes.append("playwright-docker not found on PATH")
        docker_reach = Reachability.SKIPPED
    else:
        docker_reach = Reachability.SKIPPED
        notes.append(
            "docker HTTP probe is performed by doctor --probe-docker or during run preflight"
        )

    if status.is_wsl:
        notes.append("WSL environment detected")

    return ResolveReport(
        local_url=target.local_url,
        is_loopback=target.is_loopback,
        host_alias=HOST_ALIAS,
        host_gateway_arg=selected_route.docker_arg,
        host_route_strategy=selected_route.strategy,
        bridge_required=bridge_required,
        docker_url_strategy=docker_url_strategy,
        docker_url_preview=docker_url_preview,
        host_reachability=host_reach.value,
        docker_reachability=docker_reach.value,
        notes=notes,
        tooling={
            "docker": status.docker_path,
            "playwright_docker": status.playwright_docker_path,
            "wsl": status.is_wsl,
        },
        possible_cause=possible_cause,
    )


def format_resolve_report(report: ResolveReport) -> str:
    lines = [
        f"Local URL:              {report.local_url}",
        f"Loopback target:        {'yes' if report.is_loopback else 'no'}",
        f"Host alias:             {report.host_alias} ({report.host_gateway_arg})",
        f"Bridge required:        {'yes' if report.bridge_required else 'no'}",
        f"Docker URL strategy:    {report.docker_url_strategy}",
        f"Docker URL preview:     {report.docker_url_preview or '(assigned dynamically by run)'}",
        f"Reachability (host):    {report.host_reachability}",
        f"Reachability (docker):  {report.docker_reachability}",
    ]
    if report.possible_cause:
        lines.append(f"Possible cause:         {report.possible_cause}")
    if report.notes:
        lines.append("Notes:")
        lines.extend(f"  - {note}" for note in report.notes)
    lines.append(f"docker:                 {report.tooling.get('docker') or '(missing)'}")
    lines.append(
        f"playwright-docker:      {report.tooling.get('playwright_docker') or '(missing)'}"
    )
    return "\n".join(lines)


def format_resolve_json(report: ResolveReport) -> str:
    return render_json(report.to_dict(), sort_keys=True)
