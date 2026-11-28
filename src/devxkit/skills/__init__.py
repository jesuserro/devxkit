"""Read-only discovery of global and project-local agent skills."""

from .discovery import SkillsIndex, build_skills_index, resolve_effective_skill
from .models import SkillRecord, SkillSource, SkillsPathsInfo

__all__ = [
    "SkillRecord",
    "SkillSource",
    "SkillsIndex",
    "SkillsPathsInfo",
    "build_skills_index",
    "resolve_effective_skill",
]
