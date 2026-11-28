"""Read-only assessment of project languages versus Serena LSP coverage."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".gitnexus",
        ".agents",
        ".claude",
        ".codex",
        ".cursor",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".serena",
        ".tox",
        ".venv",
        ".opencode",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "vendor",
    }
)
_PYTHON_MARKERS = frozenset(
    {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"}
)
_TYPESCRIPT_MARKERS = frozenset(
    {"package.json", "tsconfig.json", "jsconfig.json", "deno.json", "deno.jsonc"}
)
_PYTHON_EXTENSIONS = frozenset({".py", ".pyi"})
_TYPESCRIPT_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
_PYTHON_SERVERS = frozenset(
    {"python", "python_basedpyright", "python_jedi", "python_pyrefly", "python_ty"}
)
_TYPESCRIPT_SERVERS = frozenset(
    {"angular", "deno", "svelte", "typescript", "typescript_vts", "vue"}
)
_SCAN_FILE_LIMIT = 20_000


@dataclass(frozen=True, slots=True)
class SerenaReadiness:
    status: str
    detected_languages: tuple[str, ...]
    configured_servers: tuple[str, ...]
    missing_languages: tuple[str, ...]
    config_status: str
    detail: str
    recommendation: str


def detect_project_languages(root: Path) -> tuple[str, ...]:
    """Detect Python and TypeScript/JavaScript from markers and source files."""
    detected: set[str] = set()
    project_contract = root / ".project.toml"
    if project_contract.is_file():
        try:
            with project_contract.open("rb") as handle:
                payload = tomllib.load(handle)
            project = payload.get("project")
            project_type = project.get("type") if isinstance(project, dict) else None
            if isinstance(project_type, str):
                normalized_type = project_type.strip().lower()
                if normalized_type == "python":
                    detected.add("python")
                elif normalized_type in {"javascript", "typescript"}:
                    detected.add("typescript")
        except (OSError, tomllib.TOMLDecodeError):
            pass
    root_names = {path.name for path in root.iterdir()} if root.is_dir() else set()
    if root_names & _PYTHON_MARKERS:
        detected.add("python")
    if root_names & _TYPESCRIPT_MARKERS:
        detected.add("typescript")

    scanned = 0
    for _current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if name not in _IGNORED_DIRS)
        for filename in sorted(files):
            scanned += 1
            suffix = Path(filename).suffix.lower()
            if suffix in _PYTHON_EXTENSIONS:
                detected.add("python")
            elif suffix in _TYPESCRIPT_EXTENSIONS:
                detected.add("typescript")
            if detected == {"python", "typescript"} or scanned >= _SCAN_FILE_LIMIT:
                break
        if detected == {"python", "typescript"} or scanned >= _SCAN_FILE_LIMIT:
            break
    return tuple(sorted(detected))


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        payload = yaml.safe_load(handle)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError("top level must be a mapping")
    return payload


def load_serena_language_servers(root: Path) -> tuple[tuple[str, ...], str, str | None]:
    """Load effective Serena servers, including project.local.yml overrides."""
    config = root / ".serena" / "project.yml"
    local = root / ".serena" / "project.local.yml"
    if not config.is_file():
        return (), "missing", None
    try:
        payload = _read_yaml_mapping(config)
        if local.is_file():
            override = _read_yaml_mapping(local)
            payload.update(override)
        raw_servers = payload.get("language_servers")
        if not isinstance(raw_servers, list) or not all(
            isinstance(item, str) and item.strip() for item in raw_servers
        ):
            raise ValueError("language_servers must be a list of names")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return (), "invalid", str(exc)
    return tuple(item.strip() for item in raw_servers), "present", None


def _missing_coverage(languages: tuple[str, ...], servers: tuple[str, ...]) -> tuple[str, ...]:
    configured = set(servers)
    missing: list[str] = []
    if "python" in languages and configured.isdisjoint(_PYTHON_SERVERS):
        missing.append("python")
    if "typescript" in languages and configured.isdisjoint(_TYPESCRIPT_SERVERS):
        missing.append("typescript")
    return tuple(missing)


def _display_languages(languages: tuple[str, ...]) -> str:
    labels = {"python": "Python", "typescript": "TypeScript/JavaScript"}
    return ", ".join(labels[item] for item in languages)


def assess_serena_readiness(root: Path) -> SerenaReadiness:
    languages = detect_project_languages(root)
    servers, config_status, config_error = load_serena_language_servers(root)

    if not languages:
        return SerenaReadiness(
            status="INFO",
            detected_languages=(),
            configured_servers=servers,
            missing_languages=(),
            config_status=config_status,
            detail="no Python or TypeScript/JavaScript project sources detected",
            recommendation="Serena configuration remains project-specific.",
        )

    if config_status == "missing":
        detected = _display_languages(languages)
        return SerenaReadiness(
            status="WARN",
            detected_languages=languages,
            configured_servers=(),
            missing_languages=languages,
            config_status=config_status,
            detail=f"{detected} detected; .serena/project.yml is missing",
            recommendation=(
                "Serena configuration remains project-specific; create it with "
                "`serena project create` and select only the detected languages."
            ),
        )

    if config_status == "invalid":
        return SerenaReadiness(
            status="WARN",
            detected_languages=languages,
            configured_servers=(),
            missing_languages=languages,
            config_status=config_status,
            detail=f"Serena project configuration has invalid YAML or shape ({config_error})",
            recommendation=(
                "Serena configuration remains project-specific; repair "
                ".serena/project.yml or project.local.yml."
            ),
        )

    missing = _missing_coverage(languages, servers)
    if missing:
        missing_text = ", ".join(
            "Python semantic coverage missing"
            if item == "python"
            else "TypeScript/JavaScript semantic coverage missing"
            for item in missing
        )
        return SerenaReadiness(
            status="WARN",
            detected_languages=languages,
            configured_servers=servers,
            missing_languages=missing,
            config_status=config_status,
            detail=f"{missing_text} (configured: {', '.join(servers) or 'none'})",
            recommendation=(
                "Serena configuration remains project-specific; add a matching server to "
                ".serena/project.yml (or project.local.yml for a local override)."
            ),
        )

    return SerenaReadiness(
        status="OK",
        detected_languages=languages,
        configured_servers=servers,
        missing_languages=(),
        config_status=config_status,
        detail=(f"covered for {_display_languages(languages)} (configured: {', '.join(servers)})"),
        recommendation="Serena configuration remains project-specific.",
    )
