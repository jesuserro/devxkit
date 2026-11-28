"""Read-only static detection of common project capabilities."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devxkit.nested_python import NestedPythonProject, discover_nested_python_projects
from devxkit.serena_readiness import assess_serena_readiness

STATUS_OK = "OK"
STATUS_INFO = "INFO"
STATUS_WARN = "WARN"

PYTHON_PROJECT_FILES: tuple[tuple[str, str], ...] = (
    ("pyproject.toml", "pyproject.toml"),
    ("setup.py", "setup.py"),
    ("setup.cfg", "setup.cfg"),
)

COMPOSE_FILES: tuple[tuple[str, str], ...] = (
    ("compose.yaml", "compose.yaml"),
    ("compose.yml", "compose.yml"),
    ("docker-compose.yaml", "docker-compose.yaml"),
    ("docker-compose.yml", "docker-compose.yml"),
)

DB_DOC_FILES: tuple[tuple[str, str], ...] = (
    ("docs/db/snapshot.md", "docs/db/snapshot.md"),
    ("docs/db/erd.mmd", "docs/db/erd.mmd"),
    ("docs/db/issues.md", "docs/db/issues.md"),
    ("docs/db/snapshot.json", "docs/db/snapshot.json"),
)

AGENT_ENTRYPOINTS: tuple[tuple[str, str], ...] = (
    ("AGENTS.md", "AGENTS.md"),
    ("CLAUDE.md", "CLAUDE.md"),
    (".cursor/rules", ".cursor/rules"),
    (".opencode", ".opencode"),
)

DEP_FASTAPI = "fastapi"
DEP_DAGSTER = "dagster"
DEP_AIRFLOW = "apache-airflow"

_REQUIREMENTS_SCAN_LIMIT = 20
_DEFINITIONS_SCAN_LIMIT = 8


@dataclass(frozen=True, slots=True)
class CapabilityResult:
    status: str
    label: str
    detail: str

    @property
    def message(self) -> str:
        return f"{self.label}: {self.detail}"


def _normalize_dependency(name: str) -> str:
    cleaned = name.strip().lower()
    cleaned = cleaned.split("[", 1)[0]
    cleaned = re.split(r"[<>=!~;]", cleaned, maxsplit=1)[0]
    return cleaned.strip()


def _iter_dependency_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _iter_dependency_strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_dependency_strings(item)


def _parse_requirements_file(path: Path) -> set[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    deps: set[str] = set()
    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        deps.add(_normalize_dependency(line))
    return deps


def _load_requirements_dependencies(root: Path) -> set[str]:
    deps: set[str] = set()
    requirements_txt = root / "requirements.txt"
    if requirements_txt.is_file():
        deps |= _parse_requirements_file(requirements_txt)

    requirements_dir = root / "requirements"
    if requirements_dir.is_dir():
        for index, path in enumerate(sorted(requirements_dir.glob("*.txt"))):
            if index >= _REQUIREMENTS_SCAN_LIMIT:
                break
            deps |= _parse_requirements_file(path)
    return deps


def _load_pyproject_payload(root: Path) -> dict[str, Any] | None:
    path = root / "pyproject.toml"
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def collect_dependency_names(root: Path) -> set[str]:
    """Collect normalized dependency names from pyproject and requirements files."""
    deps: set[str] = set()
    deps |= _load_requirements_dependencies(root)

    payload = _load_pyproject_payload(root)
    if payload is None:
        return deps

    project = payload.get("project")
    if isinstance(project, dict):
        deps |= {
            _normalize_dependency(item)
            for item in _iter_dependency_strings(project.get("dependencies"))
        }
        optional = project.get("optional-dependencies")
        if isinstance(optional, dict):
            for group_deps in optional.values():
                deps |= {
                    _normalize_dependency(item) for item in _iter_dependency_strings(group_deps)
                }

    tool = payload.get("tool")
    if isinstance(tool, dict):
        uv_section = tool.get("uv")
        if isinstance(uv_section, dict):
            deps |= {
                _normalize_dependency(item)
                for item in _iter_dependency_strings(uv_section.get("dev-dependencies"))
            }

    dependency_groups = payload.get("dependency-groups")
    if isinstance(dependency_groups, dict):
        for group_deps in dependency_groups.values():
            deps |= {_normalize_dependency(item) for item in _iter_dependency_strings(group_deps)}

    return deps


def _load_project_toml_payload(root: Path) -> dict[str, Any] | None:
    path = root / ".project.toml"
    if not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _first_existing(root: Path, candidates: Iterable[tuple[str, str]]) -> str | None:
    for relative, label in candidates:
        if (root / relative).exists():
            return label
    return None


def _format_nested_python_evidence(nested: tuple[NestedPythonProject, ...]) -> str:
    paths = ", ".join(f"{item.path}/pyproject.toml" for item in nested)
    if len(nested) == 1:
        return f"nested: {paths}"
    return f"nested: {len(nested)} projects; {paths}"


def _format_nested_uv_evidence(nested: tuple[NestedPythonProject, ...]) -> str | None:
    uv_projects = [item for item in nested if item.has_uv]
    if not uv_projects:
        return None
    parts: list[str] = []
    for item in uv_projects:
        if "uv.lock" in item.markers:
            parts.append(f"{item.path}/uv.lock")
        elif "[tool.uv]" in item.markers:
            parts.append(f"{item.path}/[tool.uv]")
    if len(uv_projects) == 1:
        return f"nested: {parts[0]}"
    return f"nested: {len(uv_projects)} projects; {', '.join(parts)}"


def _detect_python_project(root: Path, nested: tuple[NestedPythonProject, ...]) -> CapabilityResult:
    label = _first_existing(root, PYTHON_PROJECT_FILES)
    if label:
        return CapabilityResult(STATUS_OK, "Python project", f"detected ({label})")
    if nested:
        return CapabilityResult(
            STATUS_OK,
            "Python project",
            f"detected ({_format_nested_python_evidence(nested)})",
        )
    return CapabilityResult(STATUS_INFO, "Python project", "not detected")


def _detect_uv_project(root: Path, nested: tuple[NestedPythonProject, ...]) -> CapabilityResult:
    if (root / "uv.lock").is_file():
        return CapabilityResult(STATUS_OK, "uv project", "detected (uv.lock)")

    payload = _load_pyproject_payload(root)
    if isinstance(payload, dict):
        tool = payload.get("tool")
        if isinstance(tool, dict) and isinstance(tool.get("uv"), dict):
            return CapabilityResult(STATUS_OK, "uv project", "detected ([tool.uv])")

    nested_uv = _format_nested_uv_evidence(nested)
    if nested_uv:
        return CapabilityResult(STATUS_OK, "uv project", f"detected ({nested_uv})")

    return CapabilityResult(STATUS_INFO, "uv project", "not detected")


def _detect_nested_python_projects(
    nested: tuple[NestedPythonProject, ...],
) -> list[CapabilityResult]:
    if not nested:
        return []
    results: list[CapabilityResult] = []
    for item in nested:
        contract_parts: list[str] = []
        for marker in item.markers:
            if marker == ".python-version" and item.python_version:
                contract_parts.append(f".python-version={item.python_version}")
            else:
                contract_parts.append(marker)
        contract = ", ".join(contract_parts)
        results.append(
            CapabilityResult(
                STATUS_OK,
                "Nested Python/uv project",
                f"detected ({item.path}: {contract})",
            )
        )
    return results


def _detect_fastapi(_root: Path, deps: set[str]) -> CapabilityResult:
    if DEP_FASTAPI in deps:
        return CapabilityResult(STATUS_OK, "FastAPI", "detected (dependency: fastapi)")
    return CapabilityResult(STATUS_INFO, "FastAPI", "not detected")


def _detect_docker_compose(root: Path) -> CapabilityResult:
    label = _first_existing(root, COMPOSE_FILES)
    if label:
        return CapabilityResult(STATUS_OK, "Docker Compose", f"detected ({label})")
    return CapabilityResult(STATUS_INFO, "Docker Compose", "not detected")


def _detect_postgresql_contract(root: Path) -> CapabilityResult:
    payload = _load_project_toml_payload(root)
    if payload is None:
        return CapabilityResult(STATUS_INFO, "PostgreSQL contract", "not detected")

    db_section = payload.get("db")
    if db_section is None:
        return CapabilityResult(STATUS_INFO, "PostgreSQL contract", "not detected")
    if not isinstance(db_section, dict):
        return CapabilityResult(STATUS_INFO, "PostgreSQL contract", "not detected")

    engine = db_section.get("engine")
    if isinstance(engine, str) and engine.strip().lower() == "postgresql":
        return CapabilityResult(
            STATUS_OK,
            "PostgreSQL contract",
            "detected ([db].engine = postgresql)",
        )
    if isinstance(engine, str) and engine.strip():
        return CapabilityResult(
            STATUS_INFO,
            "PostgreSQL contract",
            f"not detected ([db].engine = {engine.strip()})",
        )
    return CapabilityResult(STATUS_INFO, "PostgreSQL contract", "not detected")


def _detect_db_docs(root: Path) -> CapabilityResult:
    label = _first_existing(root, DB_DOC_FILES)
    if label:
        return CapabilityResult(STATUS_OK, "DB docs", f"detected ({label})")
    return CapabilityResult(STATUS_INFO, "DB docs", "not detected")


def _detect_agent_entrypoint(root: Path) -> CapabilityResult:
    found = [label for relative, label in AGENT_ENTRYPOINTS if (root / relative).exists()]
    if found:
        return CapabilityResult(STATUS_OK, "Agent entrypoint", f"detected ({', '.join(found)})")
    return CapabilityResult(STATUS_INFO, "Agent entrypoint", "not detected")


def _detect_agent_assets(root: Path) -> list[CapabilityResult]:
    results: list[CapabilityResult] = []
    agents_dir = root / ".agents"
    if not agents_dir.is_dir():
        results.append(CapabilityResult(STATUS_INFO, "Agent assets", "not detected"))
        return results

    evidence = [".agents/"]
    if (agents_dir / "skills").is_dir():
        evidence.append(".agents/skills/")
    results.append(CapabilityResult(STATUS_OK, "Agent assets", f"detected ({', '.join(evidence)})"))

    if (agents_dir / "context").exists():
        results.append(
            CapabilityResult(
                STATUS_INFO,
                "Generated agent context",
                "present (.agents/context/)",
            )
        )
    return results


def _detect_dagster(root: Path, deps: set[str]) -> CapabilityResult:
    if DEP_DAGSTER in deps:
        return CapabilityResult(STATUS_OK, "Dagster", "detected (dependency: dagster)")

    for filename in ("dagster.yaml", "workspace.yaml"):
        if (root / filename).is_file():
            return CapabilityResult(STATUS_OK, "Dagster", f"detected ({filename})")

    src_dir = root / "src"
    if src_dir.is_dir():
        for index, path in enumerate(sorted(src_dir.glob("*/definitions.py"))):
            if index >= _DEFINITIONS_SCAN_LIMIT:
                break
            relative = path.relative_to(root).as_posix()
            return CapabilityResult(STATUS_OK, "Dagster", f"detected ({relative})")

    return CapabilityResult(STATUS_INFO, "Dagster", "not detected")


def _detect_airflow(root: Path, deps: set[str]) -> CapabilityResult:
    if DEP_AIRFLOW in deps:
        return CapabilityResult(STATUS_OK, "Airflow", "detected (dependency: apache-airflow)")

    if (root / "dags").is_dir():
        return CapabilityResult(STATUS_OK, "Airflow", "detected (dags/)")

    if (root / "airflow.cfg").is_file():
        return CapabilityResult(STATUS_OK, "Airflow", "detected (airflow.cfg)")

    return CapabilityResult(STATUS_INFO, "Airflow", "not detected")


def detect_capabilities(root: Path) -> list[CapabilityResult]:
    """Return ordered capability detection results for a project root."""
    deps = collect_dependency_names(root)
    nested = discover_nested_python_projects(root)
    results: list[CapabilityResult] = [
        _detect_python_project(root, nested),
        _detect_uv_project(root, nested),
    ]
    results.extend(_detect_nested_python_projects(nested))
    results.extend(
        [
            _detect_fastapi(root, deps),
            _detect_docker_compose(root),
            _detect_postgresql_contract(root),
            _detect_db_docs(root),
            _detect_agent_entrypoint(root),
        ]
    )
    results.extend(_detect_agent_assets(root))
    results.append(_detect_dagster(root, deps))
    results.append(_detect_airflow(root, deps))
    serena = assess_serena_readiness(root)
    results.append(
        CapabilityResult(
            serena.status,
            "Serena semantic coverage",
            f"{serena.detail}. {serena.recommendation}",
        )
    )
    return results


def capability_is_detected(result: CapabilityResult) -> bool:
    """Return whether a capability was positively detected."""
    return result.status == STATUS_OK and result.detail.startswith("detected")


def format_capability_summary_line(result: CapabilityResult) -> str:
    """Format one capability for README bullet lists."""
    if capability_is_detected(result):
        evidence = result.detail.removeprefix("detected (").removesuffix(")")
        return f"- {result.label}: detected (`{evidence}`)"
    return f"- {result.label}: not detected"


def list_canonical_db_doc_files(root: Path) -> tuple[str, ...]:
    """Return existing versioned DB docs in recommended reading order."""
    reading_order = (
        "docs/db/issues.md",
        "docs/db/snapshot.md",
        "docs/db/erd.mmd",
        "docs/db/snapshot.json",
    )
    return tuple(path for path in reading_order if (root / path).is_file())


def has_canonical_db_docs(root: Path) -> bool:
    """Return whether committed DB documentation exists under docs/db/."""
    return bool(list_canonical_db_doc_files(root))


def primary_capability_results(results: list[CapabilityResult]) -> list[CapabilityResult]:
    """Return capabilities shown in context README (exclude generated-context noise)."""
    return [result for result in results if result.label != "Generated agent context"]
