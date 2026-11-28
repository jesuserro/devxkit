"""Static-only Docker and Compose file inspection."""

import re
from pathlib import Path

from devxkit.project_capabilities import CapabilityResult, capability_is_detected

COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
YAML_KEY = re.compile(r"^(\s+)([A-Za-z0-9_.-]+):(?:\s*(?:#.*)?)$")


def _compose_services(path: Path) -> tuple[str, ...]:
    services: list[str] = []
    in_services = False
    service_indent: int | None = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not in_services:
            in_services = stripped == "services:"
            continue
        if stripped and not line.startswith((" ", "\t")):
            break
        match = YAML_KEY.match(line)
        if not match:
            continue
        indent = len(match.group(1).replace("\t", "    "))
        if service_indent is None:
            service_indent = indent
        if indent == service_indent:
            services.append(match.group(2))
    return tuple(sorted(set(services)))


def inspect_docker(root: Path, capabilities: list[CapabilityResult] | None = None) -> str:
    """Report Docker/Compose files without invoking a Docker command."""
    compose_files = tuple(name for name in COMPOSE_NAMES if (root / name).is_file())
    services = {
        service for filename in compose_files for service in _compose_services(root / filename)
    }
    docker_detected = False
    if capabilities:
        for result in capabilities:
            if result.label == "Docker Compose" and capability_is_detected(result):
                docker_detected = True
                break

    lines = [
        "# Docker and Compose",
        "",
        "Static-only detection. Docker was not executed and no daemon was inspected.",
        "",
    ]
    if not docker_detected:
        lines.extend(
            [
                "Docker Compose was not detected in this repository.",
                "",
            ]
        )
    elif capabilities:
        for result in capabilities:
            if result.label == "Docker Compose":
                lines.append(f"- Capability: {result.message}")
                break
    lines.extend(
        [
            f"- Dockerfile: {'yes' if (root / 'Dockerfile').is_file() else 'no'}",
            f"- Compose files: {', '.join(compose_files) if compose_files else 'none'}",
            "",
            "## Likely Compose services",
            "",
        ]
    )
    if services:
        lines.extend(f"- `{service}`" for service in sorted(services))
    else:
        lines.append("No simple Compose service names detected.")
    return "\n".join(lines) + "\n"
