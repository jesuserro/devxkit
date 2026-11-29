"""Bounded, read-only discovery of a repository's declared version."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_MANIFEST_BYTES = 1024 * 1024
MAX_VERSION_BYTES = 256
_VERSION_LINE = re.compile(r"^v?(\d+(?:\.\d+){1,3}(?:[-+.][0-9A-Za-z.+-]{1,32})?)$")

ManifestStatus = Literal["found", "absent", "unknown"]


@dataclass(frozen=True, slots=True)
class ManifestVersion:
    """One declared version, or a bounded explanation for its absence."""

    status: ManifestStatus
    version: str | None = None
    package: str | None = None
    file: str | None = None
    detail: str | None = None


def _read_regular_file(path: Path, limit: int) -> tuple[bytes | None, str | None]:
    if path.is_symlink():
        return None, f"{path.name} is a symlink"
    if not path.exists():
        return None, None
    if not path.is_file():
        return None, f"{path.name} is not a regular file"
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError:
        return None, f"{path.name} is unreadable"
    if len(raw) > limit:
        return None, f"{path.name} exceeds the {limit}-byte read limit"
    return raw, None


def _text(path: Path, limit: int) -> tuple[str | None, str | None]:
    raw, problem = _read_regular_file(path, limit)
    if raw is None:
        return None, problem
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, f"{path.name} is not valid UTF-8"


def discover_manifest_version(root: Path) -> ManifestVersion:
    """Discover ``pyproject.toml`` > ``package.json`` > plain ``VERSION``.

    Malformed higher-precedence files do not mask a valid lower-precedence
    declaration. Every candidate read is capped and symlinks are not followed.
    """
    problems: list[str] = []

    pyproject = root / "pyproject.toml"
    text, problem = _text(pyproject, MAX_MANIFEST_BYTES)
    if problem:
        problems.append(problem)
    elif text is not None:
        try:
            payload = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            problems.append("pyproject.toml is not valid TOML")
        else:
            project = payload.get("project")
            if isinstance(project, dict) and isinstance(project.get("version"), str):
                name = project.get("name")
                return ManifestVersion(
                    status="found",
                    version=project["version"],
                    package=name if isinstance(name, str) else None,
                    file="pyproject.toml",
                )

    package_json = root / "package.json"
    text, problem = _text(package_json, MAX_MANIFEST_BYTES)
    if problem:
        problems.append(problem)
    elif text is not None:
        try:
            payload = json.loads(text)
        except ValueError:
            problems.append("package.json is not valid JSON")
        else:
            if isinstance(payload, dict) and isinstance(payload.get("version"), str):
                name = payload.get("name")
                return ManifestVersion(
                    status="found",
                    version=payload["version"],
                    package=name if isinstance(name, str) else None,
                    file="package.json",
                )

    version_file = root / "VERSION"
    text, problem = _text(version_file, MAX_VERSION_BYTES)
    if problem:
        problems.append(problem)
    elif text is not None:
        lines = text.splitlines()
        match = _VERSION_LINE.fullmatch(lines[0].strip()) if len(lines) == 1 else None
        if match is not None:
            return ManifestVersion(status="found", version=match.group(1), file="VERSION")
        problems.append("VERSION is not a single release version line")

    if problems:
        return ManifestVersion(status="unknown", detail="; ".join(problems))
    return ManifestVersion(
        status="absent",
        detail="no declared version (pyproject.toml, package.json, VERSION)",
    )
