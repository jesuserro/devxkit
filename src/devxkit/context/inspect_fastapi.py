"""Shallow FastAPI detection using static text inspection only."""

import os
from pathlib import Path

from devxkit.project_capabilities import DEP_FASTAPI, CapabilityResult, collect_dependency_names

from .models import DEFAULT_STRUCTURE_EXCLUDE

PATTERNS = ("FastAPI(", "APIRouter(", "include_router")
MAX_SOURCE_BYTES = 256_000
MAX_SOURCE_FILES = 2_000


def _python_files(root: Path) -> tuple[Path, ...]:
    excluded = set(DEFAULT_STRUCTURE_EXCLUDE)
    excluded.add("tests")
    this_module = Path(__file__).resolve()
    files: list[Path] = []
    for directory, directory_names, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        directory_names[:] = sorted(
            name
            for name in directory_names
            if name not in excluded
            and (current / name).relative_to(root).as_posix() not in excluded
            and not (current / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = current / filename
            if path.suffix != ".py" or path.is_symlink() or path.resolve() == this_module:
                continue
            files.append(path)
            if len(files) >= MAX_SOURCE_FILES:
                return tuple(files)
    return tuple(files)


def _read_prefix(path: Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as handle:
        return handle.read(MAX_SOURCE_BYTES)


def inspect_fastapi(root: Path, capabilities: list[CapabilityResult] | None = None) -> str:
    """Report likely FastAPI files without importing or executing Python."""
    deps = collect_dependency_names(root)
    dependency = DEP_FASTAPI in deps
    pyproject = root / "pyproject.toml"
    pyproject_text = _read_prefix(pyproject) if pyproject.is_file() else ""
    if not dependency and pyproject_text:
        dependency = "fastapi" in pyproject_text.casefold()

    findings: list[tuple[str, tuple[str, ...]]] = []
    for path in _python_files(root):
        text = _read_prefix(path)
        matched = tuple(pattern for pattern in PATTERNS if pattern in text)
        if matched:
            findings.append((path.relative_to(root).as_posix(), matched))

    fastapi_detected = dependency or bool(findings)
    if capabilities:
        for result in capabilities:
            if result.label == "FastAPI" and result.detail.startswith("detected"):
                fastapi_detected = True
                break

    if not fastapi_detected:
        return (
            "\n".join(
                [
                    "# FastAPI",
                    "",
                    "FastAPI was not detected in this repository.",
                    "",
                    "Static-only detection. Project code was not imported or executed.",
                    "",
                    "- FastAPI dependency: no",
                    "- Application/router patterns: not detected",
                ]
            )
            + "\n"
        )

    hint_text = pyproject_text
    readme = root / "README.md"
    if readme.is_file():
        hint_text += "\n" + _read_prefix(readme)
    run_hint = "uvicorn" in hint_text.casefold() or "fastapi run" in hint_text.casefold()
    detected = dependency or bool(findings)

    lines = [
        "# FastAPI",
        "",
        "Shallow static detection only; project code was not imported or executed.",
        "",
    ]
    if capabilities:
        for result in capabilities:
            if result.label == "FastAPI":
                lines.append(f"- Capability: {result.message}")
                break
    lines.extend(
        [
            f"- FastAPI detected: {'yes' if detected else 'no'}",
            f"- FastAPI dependency: {'yes' if dependency else 'no'}",
            f"- Run hint detected: {'yes' if run_hint else 'no'}",
            "",
            "## Likely files",
            "",
        ]
    )
    if findings:
        lines.extend(f"- `{name}` — {', '.join(patterns)}" for name, patterns in findings)
    else:
        lines.append("No FastAPI application or router patterns detected.")
    return "\n".join(lines) + "\n"
    if findings:
        lines.extend(f"- `{name}` — {', '.join(patterns)}" for name, patterns in findings)
    else:
        lines.append("No FastAPI application or router patterns detected.")
    return "\n".join(lines) + "\n"
