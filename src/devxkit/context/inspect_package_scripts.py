"""Static package.json script discovery for context hints."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

_KNOWN_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})


@dataclass(frozen=True, slots=True)
class PackageScriptsInspection:
    """Read-only view of package.json scripts (never executed)."""

    package_json_present: bool
    scripts: tuple[str, ...]
    package_manager: str | None
    error: str | None = None


def inspect_package_scripts(root: Path) -> PackageScriptsInspection:
    """Discover package.json script names without executing them."""
    path = root / "package.json"
    if not path.is_file():
        return PackageScriptsInspection(
            package_json_present=False,
            scripts=(),
            package_manager=None,
        )

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        return PackageScriptsInspection(
            package_json_present=True,
            scripts=(),
            package_manager=None,
            error=f"unable to read package.json: {error}",
        )

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return PackageScriptsInspection(
            package_json_present=True,
            scripts=(),
            package_manager=None,
            error="package.json is not valid JSON",
        )

    if not isinstance(payload, dict):
        return PackageScriptsInspection(
            package_json_present=True,
            scripts=(),
            package_manager=None,
            error="package.json root must be an object",
        )

    scripts_payload = payload.get("scripts")
    scripts: tuple[str, ...]
    if isinstance(scripts_payload, dict):
        scripts = tuple(
            sorted(str(name) for name in scripts_payload if isinstance(name, str) and name.strip())
        )
    else:
        scripts = ()

    return PackageScriptsInspection(
        package_json_present=True,
        scripts=scripts,
        package_manager=_detect_package_manager(payload),
    )


def render_package_scripts_section(inspection: PackageScriptsInspection) -> list[str]:
    """Render markdown lines for tests.md / context hints."""
    lines = [
        "## Package scripts",
        "",
        "Hints only; not automatic authorization. Scripts are not executed by this inspection.",
        "",
    ]
    if not inspection.package_json_present:
        lines.append("No package.json detected.")
        return lines

    if inspection.error is not None:
        lines.append(f"package.json: {inspection.error}")
        return lines

    if inspection.package_manager is not None:
        lines.append(f"- packageManager: `{inspection.package_manager}`")
    else:
        lines.append("- packageManager: unknown (script names only; no runner invented)")

    if not inspection.scripts:
        lines.append("- scripts: none declared")
        return lines

    lines.append("- Available package scripts:")
    for name in inspection.scripts:
        suggestion = _suggested_run(inspection.package_manager, name)
        if suggestion is not None:
            lines.append(f"  - `{name}` → `{suggestion}`")
        else:
            lines.append(f"  - `{name}`")
    return lines


def _detect_package_manager(payload: dict[object, object]) -> str | None:
    value = payload.get("packageManager")
    if not isinstance(value, str) or not value.strip():
        return None
    name = value.strip().split("@", 1)[0].casefold()
    if name in _KNOWN_RUNNERS:
        return name
    return None


def _suggested_run(package_manager: str | None, script: str) -> str | None:
    if package_manager is None:
        return None
    if package_manager == "npm":
        return f"npm run {script}"
    if package_manager == "pnpm":
        return f"pnpm run {script}"
    if package_manager == "yarn":
        return f"yarn {script}"
    if package_manager == "bun":
        return f"bun run {script}"
    return None
