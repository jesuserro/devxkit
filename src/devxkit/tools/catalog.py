"""Explicit toolchain status catalog (not a package manager).

Ownership authority remains with uv / mise; this module only names which
tools humans and agents should see in ``devxkit tools status``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class UvToolSpec:
    """Python CLI owned by the tools/devxkit uv project."""

    name: str
    package: str
    version_args: tuple[str, ...] = ("--version",)


@dataclass(frozen=True, slots=True)
class MiseToolSpec:
    """Standalone CLI owned by mise (Aqua Registry backend)."""

    name: str
    mise_key: str
    version_args: tuple[str, ...] = ("--version",)


# Explicit allowlist — do not treat every dependency-group entry as a "tool".
# jsonschema is a library used by tests/schemas, not a human-facing toolchain CLI.
UV_STATUS_TOOLS: tuple[UvToolSpec, ...] = (
    UvToolSpec(name="ty", package="ty"),
    UvToolSpec(name="ruff", package="ruff"),
    UvToolSpec(name="pytest", package="pytest"),
)

MISE_STATUS_TOOLS: tuple[MiseToolSpec, ...] = (
    MiseToolSpec(name="actionlint", mise_key="aqua:rhysd/actionlint", version_args=("-version",)),
    MiseToolSpec(name="osv-scanner", mise_key="aqua:google/osv-scanner"),
)
