"""Read-only toolchain status (uv + optional mise visibility)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .catalog import MISE_STATUS_TOOLS, UV_STATUS_TOOLS, UvToolSpec

ToolOwner = Literal["uv", "mise"]
ToolStatus = Literal["OK", "MISMATCH", "MISSING", "NOT_APPLICABLE", "UNVERIFIABLE"]

_VERSION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+){1,3}(?:[a-zA-Z0-9._+-]*)?)")
Runner = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class ToolRow:
    name: str
    owner: ToolOwner
    declared: str | None
    locked: str | None
    effective: str | None
    status: ToolStatus
    detail: str = ""
    legacy: bool = False


@dataclass(frozen=True, slots=True)
class ToolchainStatusReport:
    root: Path
    rows: tuple[ToolRow, ...]
    notes: tuple[str, ...] = ()
    dotfiles_root: Path | None = None


def build_toolchain_status(
    root: Path,
    dotfiles_root: Path | None = None,
    /,
    *,
    runner: Runner | None = None,
    which: Callable[[str], str | None] | None = None,
) -> ToolchainStatusReport:
    """Collect offline toolchain status for ``root``.

    The project itself is authoritative: ``pyproject.toml``/``uv.lock`` and
    ``mise.toml`` are read from ``root``. ``dotfiles_root`` retains its public
    field name but records the discovered WorkstationKit/compatibility root only
    for diagnostics.
    """
    run = runner or subprocess.run
    find = which or shutil.which
    notes: list[str] = []
    rows: list[ToolRow] = []

    uv_project = _resolve_uv_project(root)
    rows.extend(_collect_uv_rows(uv_project, run=run, find=find, notes=notes))
    rows.extend(_collect_mise_rows(root, run=run, find=find, notes=notes))

    notes.append("Status is read-only and offline; locked != latest is not a failure.")
    notes.append("DevXKit uses ty (uv), not Pyright; consumer projects may choose differently.")
    if dotfiles_root is not None:
        notes.append(f"WorkstationKit root recorded: {dotfiles_root}")
    return ToolchainStatusReport(
        root=root, rows=tuple(rows), notes=tuple(notes), dotfiles_root=dotfiles_root
    )


def render_toolchain_status(report: ToolchainStatusReport) -> str:
    """Render a compact human-readable status table."""
    lines = [
        "devxkit tools status (read-only, offline)",
        f"Root: {report.root}",
        "",
        f"{'Tool':<14} {'Owner':<6} {'Declared':<18} {'Locked':<12} {'Effective':<12} Status",
        f"{'-' * 14} {'-' * 6} {'-' * 18} {'-' * 12} {'-' * 12} {'-' * 12}",
    ]
    for row in report.rows:
        legacy_marker = " (legacy)" if row.legacy else ""
        lines.append(
            f"{row.name:<14} {row.owner:<6} {_cell(row.declared):<18} "
            f"{_cell(row.locked):<12} {_cell(row.effective):<12} {row.status}{legacy_marker}"
        )
        if row.detail and row.status != "OK":
            lines.append(f"  → {row.detail}")
    if report.notes:
        lines.append("")
        lines.append("Notes:")
        lines.extend(f"- {note}" for note in report.notes)
    lines.append("")
    return "\n".join(lines)


def _cell(value: str | None) -> str:
    return value if value else "-"


def _resolve_uv_project(root: Path) -> Path:
    """Prefer the project root; fall back to the legacy Dotfiles nested layout."""
    if (root / "pyproject.toml").is_file():
        return root
    nested = root / "tools" / "devxkit"
    if (nested / "pyproject.toml").is_file():
        return nested
    return root


def _collect_uv_rows(
    project: Path,
    *,
    run: Runner,
    find: Callable[[str], str | None],
    notes: list[str],
) -> list[ToolRow]:
    pyproject = project / "pyproject.toml"
    lock_path = project / "uv.lock"
    declared_map = _parse_uv_declared(pyproject)
    locked_map, lock_error = _parse_uv_lock(lock_path)

    if lock_error:
        notes.append(f"uv.lock: {lock_error}")

    rows: list[ToolRow] = []
    for spec in UV_STATUS_TOOLS:
        declared = declared_map.get(spec.package)
        locked = locked_map.get(spec.package) if locked_map is not None else None
        effective: str | None = None
        detail = ""

        if not pyproject.is_file():
            status: ToolStatus = "NOT_APPLICABLE"
            detail = "pyproject.toml not present; uv-managed tools not applicable"
        elif locked_map is None:
            status = "UNVERIFIABLE"
            detail = lock_error or "uv.lock unavailable"
        elif find("uv") is None:
            status = "MISSING"
            detail = "uv binary not found on PATH"
        else:
            effective, probe_error = _probe_uv_effective(project, spec, run=run)
            if effective is None:
                status = "MISSING"
                detail = probe_error or "existing project tool version unavailable"
                if locked:
                    detail += f"; hint: uv sync --locked --project {project}"
            elif locked and _versions_match(locked, effective):
                status = "OK"
            elif locked and effective:
                status = "MISMATCH"
                detail = f"locked {locked} != effective {effective}"
            else:
                status = "UNVERIFIABLE"
                detail = "locked version missing for package"

        rows.append(
            ToolRow(
                name=spec.name,
                owner="uv",
                declared=declared,
                locked=locked,
                effective=effective,
                status=status,
                detail=detail,
            )
        )
    return rows


def _collect_mise_rows(
    root: Path,
    *,
    run: Runner,
    find: Callable[[str], str | None],
    notes: list[str],
) -> list[ToolRow]:
    mise_toml = root / "mise.toml"
    declared_map = _parse_mise_declared(mise_toml)
    installed = (
        _probe_mise_ls_json(root, run=run)
        if mise_toml.is_file() and find("mise") is not None
        else None
    )
    if mise_toml.is_file() and find("mise") is None:
        notes.append("mise binary not found on PATH; mise tool effective versions unverifiable")

    has_mise_toml = mise_toml.is_file()
    rows: list[ToolRow] = []
    for spec in MISE_STATUS_TOOLS:
        declared = declared_map.get(spec.mise_key)
        locked = declared  # mise.toml pin is the declared/locked contract for these tools
        effective: str | None = None
        detail = ""

        if not has_mise_toml:
            status: ToolStatus = "NOT_APPLICABLE"
            detail = "mise.toml not present; mise-managed tools are legacy/optional"
        elif declared is None:
            status = "UNVERIFIABLE"
            detail = f"{spec.mise_key} not found in mise.toml"
        elif find("mise") is None:
            status = "MISSING"
            detail = "mise binary not found on PATH"
        else:
            effective = _effective_from_mise_ls(installed, spec.mise_key)
            if effective is None:
                status = "UNVERIFIABLE"
                detail = "installed version not proven; no implicit mise exec/install"

            elif _versions_match(declared, effective):
                status = "OK"
            else:
                status = "MISMATCH"
                detail = f"declared {declared} != effective {effective}"

        rows.append(
            ToolRow(
                name=spec.name,
                owner="mise",
                declared=declared,
                locked=locked,
                effective=effective,
                status=status,
                detail=detail,
                legacy=True,
            )
        )
    return rows


def _parse_uv_declared(pyproject: Path) -> dict[str, str]:
    if not pyproject.is_file():
        return {}
    try:
        payload = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    groups = payload.get("dependency-groups")
    if not isinstance(groups, dict):
        return {}
    raw = groups.get("dev")
    if not isinstance(raw, list):
        return {}
    declared: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, str):
            continue
        name, spec = _split_requirement(item)
        if name in {tool.package for tool in UV_STATUS_TOOLS}:
            declared[name] = spec
    return declared


def _parse_uv_lock(lock_path: Path) -> tuple[dict[str, str] | None, str | None]:
    if not lock_path.is_file():
        return None, "missing"
    try:
        payload = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        return None, f"unreadable ({error})"
    packages = payload.get("package")
    if not isinstance(packages, list):
        return None, "invalid structure"
    locked: dict[str, str] = {}
    for entry in packages:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        if isinstance(name, str) and isinstance(version, str):
            locked[name] = version
    return locked, None


def _parse_mise_declared(mise_toml: Path) -> dict[str, str]:
    if not mise_toml.is_file():
        return {}
    try:
        payload = tomllib.loads(mise_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    tools = payload.get("tools")
    if not isinstance(tools, dict):
        return {}
    declared: dict[str, str] = {}
    for key, value in tools.items():
        if isinstance(key, str) and isinstance(value, str):
            declared[key] = value
    return declared


def _probe_uv_effective(
    project: Path,
    spec: UvToolSpec,
    *,
    run: Runner,
) -> tuple[str | None, str | None]:
    # Do not use `uv run`, even with --no-sync: it can create a virtual
    # environment or resolve a tool from PATH. Inspect an existing executable.
    env_dir = Path(os.environ.get("UV_PROJECT_ENVIRONMENT") or ".venv")
    if not env_dir.is_absolute():
        env_dir = project / env_dir
    candidates = (env_dir / "bin" / spec.name, env_dir / "Scripts" / f"{spec.name}.exe")
    executable = next((p for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)
    if executable is None:
        return None, "tool not installed in the existing project environment"
    try:
        completed = run(
            [str(executable), *spec.version_args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            cwd=project,
        )
    except (OSError, subprocess.SubprocessError):
        return None, "existing project tool version probe failed"
    if completed.returncode != 0:
        return None, f"existing project tool exited with code {completed.returncode}"
    return extract_version_token(completed.stdout), None


def _probe_mise_ls_json(root: Path, *, run: Runner) -> Mapping[str, Any] | None:
    try:
        completed = run(
            ["mise", "ls", "--installed", "--json"],
            cwd=root,
            env={**os.environ, "MISE_OFFLINE": "1", "MISE_AUTO_INSTALL": "0"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _effective_from_mise_ls(payload: Mapping[str, Any] | None, mise_key: str) -> str | None:
    if payload is None:
        return None
    entries = payload.get(mise_key)
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("active") is True and isinstance(entry.get("version"), str):
            return entry["version"]
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("version"), str):
            return entry["version"]
    return None


def _split_requirement(item: str) -> tuple[str, str]:
    for sep in (">=", "==", "~=", "!=", "<=", "<", ">"):
        if sep in item:
            name, rest = item.split(sep, 1)
            return name.strip(), f"{sep}{rest.strip()}"
    return item.strip(), item.strip()


def extract_version_token(text: str) -> str | None:
    """Pull the first useful version token from a --version style blob."""
    for line in text.splitlines():
        match = _VERSION_TOKEN_RE.search(line)
        if match:
            return match.group(1)
    match = _VERSION_TOKEN_RE.search(text)
    return match.group(1) if match else None


def _versions_match(expected: str, effective: str) -> bool:
    left = expected.lstrip("vV")
    right = effective.lstrip("vV")
    return left == right or right.startswith(left) or left.startswith(right)


def ownership_pairs(rows: Sequence[ToolRow]) -> dict[str, set[str]]:
    """Map tool name → owners (for double-declaration diagnostics/tests)."""
    mapping: dict[str, set[str]] = {}
    for row in rows:
        mapping.setdefault(row.name, set()).add(row.owner)
    return mapping
