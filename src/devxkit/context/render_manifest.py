"""Deterministic context pack schema manifest."""

from __future__ import annotations

import json

from .models import (
    CONTEXT_GENERATOR,
    CONTEXT_MANIFEST_FILENAME,
    CONTEXT_PACK_FEATURES,
    CONTEXT_SCHEMA_VERSION,
    DEFAULT_CONTEXT_OUTPUT_DIR,
    CommandDeclarations,
    ContextConfig,
)


def relative_output_dir(config: ContextConfig) -> str:
    """Return a project-relative output directory path when possible."""
    try:
        return config.output_dir.relative_to(config.project_root.resolve()).as_posix()
    except ValueError:
        return DEFAULT_CONTEXT_OUTPUT_DIR


def pack_features(command_declarations: CommandDeclarations) -> tuple[str, ...]:
    """Return stable feature flags for the generated context pack."""
    features = list(CONTEXT_PACK_FEATURES)
    if (
        command_declarations.safe
        or command_declarations.human_only
        or command_declarations.rejected
        or command_declarations.notes
    ):
        features.append("project_toml_commands")
    return tuple(sorted(features))


def pack_file_names(
    top_file_names: tuple[str, ...],
    db_file_names: tuple[str, ...],
) -> tuple[str, ...]:
    """Return the stable manifest file list including the manifest itself."""
    return tuple(
        sorted(
            (
                *top_file_names,
                CONTEXT_MANIFEST_FILENAME,
                "README.md",
                "issues.md",
                "db/README.md",
                *(f"db/{filename}" for filename in db_file_names),
            )
        )
    )


def render_context_json(
    *,
    output_dir: str,
    files: tuple[str, ...],
    features: tuple[str, ...],
    checksums: dict[str, str],
) -> str:
    payload = {
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "generator": CONTEXT_GENERATOR,
        "output_dir": output_dir,
        "files": list(files),
        "features": list(features),
        "checksums": checksums,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"
