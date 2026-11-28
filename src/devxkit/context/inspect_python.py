"""Static Python project signal inspection."""

import tomllib
from pathlib import Path
from typing import Any

from devxkit.project_capabilities import CapabilityResult, capability_is_detected


def _dependency_names(payload: dict[str, Any]) -> tuple[str, ...]:
    values: list[str] = []
    project = payload.get("project", {})
    if isinstance(project, dict):
        dependencies = project.get("dependencies", [])
        if isinstance(dependencies, list):
            values.extend(item for item in dependencies if isinstance(item, str))
        optional = project.get("optional-dependencies", {})
        if isinstance(optional, dict):
            for group in optional.values():
                if isinstance(group, list):
                    values.extend(item for item in group if isinstance(item, str))
    groups = payload.get("dependency-groups", {})
    if isinstance(groups, dict):
        for group in groups.values():
            if isinstance(group, list):
                values.extend(item for item in group if isinstance(item, str))
    return tuple(value.casefold() for value in values)


def _capability_line(capabilities: list[CapabilityResult], label: str) -> str | None:
    for result in capabilities:
        if result.label == label:
            return result.message
    return None


def inspect_python(root: Path, capabilities: list[CapabilityResult] | None = None) -> str:
    capability_results = capabilities if capabilities is not None else []
    pyproject = root / "pyproject.toml"
    payload: dict[str, Any] = {}
    if pyproject.is_file():
        try:
            with pyproject.open("rb") as handle:
                payload = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError):
            payload = {}
    tool = payload.get("tool", {}) if isinstance(payload, dict) else {}
    dependencies = _dependency_names(payload)
    package_layouts = [name for name in ("src", "packages", "tests") if (root / name).exists()]
    layout = ", ".join(package_layouts) if package_layouts else "not detected"
    fastapi_present = any("fastapi" in item for item in dependencies)

    python_cap = _capability_line(capability_results, "Python project")
    uv_cap = _capability_line(capability_results, "uv project")
    python_detected = any(
        capability_is_detected(result)
        for result in capability_results
        if result.label == "Python project"
    )

    lines = [
        "# Python",
        "",
    ]
    if not python_detected:
        lines.extend(
            [
                "Python project signals were not detected in this repository.",
                "",
            ]
        )
    if python_cap:
        lines.append(f"- Capability: {python_cap}")
    if uv_cap:
        lines.append(f"- Capability: {uv_cap}")
    has_ruff = isinstance(tool, dict) and "ruff" in tool
    has_pytest = isinstance(tool, dict) and "pytest" in tool
    has_typer = any("typer" in item for item in dependencies)
    lines.extend(
        [
            f"- pyproject.toml: {'yes' if pyproject.is_file() else 'no'}",
            f"- uv.lock: {'yes' if (root / 'uv.lock').is_file() else 'no'}",
            f"- Package/test layout: {layout}",
            f"- Ruff configuration: {'yes' if has_ruff else 'no'}",
            f"- pytest configuration: {'yes' if has_pytest else 'no'}",
            f"- Typer dependency: {'yes' if has_typer else 'no'}",
            f"- FastAPI dependency: {'yes' if fastapi_present else 'no'}",
        ]
    )
    return "\n".join(lines) + "\n"
