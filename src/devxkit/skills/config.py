"""Optional `[devxkit.skills]` configuration from `.project.toml`."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..compat import product_config


class SkillsConfigError(ValueError):
    """Raised when `[devxkit.skills]` configuration is invalid."""


@dataclass(frozen=True, slots=True)
class SkillsConfig:
    paths: tuple[str, ...] = ()
    enabled: tuple[str, ...] = ()


def load_skills_config(project_root: Path) -> SkillsConfig:
    config_path = project_root / ".project.toml"
    if not config_path.is_file():
        return SkillsConfig()

    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return SkillsConfig()

    devxkit_payload = product_config(payload)
    if not isinstance(devxkit_payload, dict):
        return SkillsConfig()

    skills_payload = devxkit_payload.get("skills")
    if not isinstance(skills_payload, dict):
        return SkillsConfig()

    paths = _parse_paths(skills_payload.get("paths"))
    enabled = _parse_enabled(skills_payload.get("enabled"))
    return SkillsConfig(paths=paths, enabled=enabled)


def _parse_paths(raw_paths: object) -> tuple[str, ...]:
    if raw_paths is None:
        return ()
    if not isinstance(raw_paths, list):
        raise SkillsConfigError("[devxkit.skills].paths must be a list of strings")
    return tuple(item.strip() for item in raw_paths if isinstance(item, str) and item.strip())


def _parse_enabled(raw_enabled: object) -> tuple[str, ...]:
    if raw_enabled is None:
        return ()
    if not isinstance(raw_enabled, list):
        raise SkillsConfigError("[devxkit.skills].enabled must be a list of strings")
    enabled: list[str] = []
    for index, item in enumerate(raw_enabled):
        if not isinstance(item, str):
            raise SkillsConfigError(
                f"[devxkit.skills].enabled[{index}] must be a string, got {type(item).__name__}"
            )
        skill_id = item.strip()
        if not skill_id:
            raise SkillsConfigError("[devxkit.skills].enabled must not contain empty strings")
        enabled.append(skill_id)
    return tuple(enabled)
