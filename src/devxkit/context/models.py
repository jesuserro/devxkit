"""Models shared by context configuration and build orchestration."""

from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONTEXT_OUTPUT_DIR = ".agents/context"
LEGACY_CONTEXT_OUTPUT_DIR = ".agent/context"
CONTEXT_SCHEMA_VERSION = 1
CONTEXT_MANIFEST_FILENAME = "context.json"
CONTEXT_GENERATOR = "devxkit context build"
CONTEXT_PACK_FEATURES = (
    "agent_guide",
    "commands_static_detection",
    "deterministic_main_pack",
)

DEFAULT_STRUCTURE_MAX_DEPTH = 4
DEFAULT_STRUCTURE_MAX_ENTRIES = 800
DEFAULT_STRUCTURE_COLLAPSED_DIRS = (".agents/skills",)
DEFAULT_STRUCTURE_EXCLUDE = (
    DEFAULT_CONTEXT_OUTPUT_DIR,
    LEGACY_CONTEXT_OUTPUT_DIR,
    ".git",
    ".gitnexus",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".venv-tools",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
)


@dataclass(frozen=True, slots=True)
class CommandDeclarations:
    safe: tuple[str, ...]
    human_only: tuple[str, ...]
    rejected: tuple[tuple[str, str], ...]
    notes: tuple[str, ...]
    warnings: tuple[str, ...]


EMPTY_COMMAND_DECLARATIONS = CommandDeclarations((), (), (), (), ())


@dataclass(frozen=True, slots=True)
class ContextConfig:
    project_root: Path
    project_config: Path | None
    project_name: str
    output_dir: Path
    include_structure: bool
    include_db: bool
    include_python: bool
    include_tests: bool
    include_make: bool
    include_config: bool
    include_fastapi: bool
    include_docker: bool
    structure_max_depth: int
    structure_max_entries: int
    structure_exclude: tuple[str, ...]
    structure_collapsed_dirs: tuple[str, ...]
    has_db_config: bool
    warnings: tuple[str, ...]
    command_declarations: CommandDeclarations


@dataclass(frozen=True, slots=True)
class ContextBuildResult:
    project_root: Path
    output_dir: Path
    written: tuple[Path, ...]
    warnings: tuple[str, ...]
