"""Helpers to keep context pack output stable across consecutive builds."""

from pathlib import Path

from devxkit.project_capabilities import STATUS_INFO, CapabilityResult


def agents_dir_contains_only_generated_context(root: Path, output_dir: Path) -> bool:
    """Return True when `.agents/` exists but only holds generated context output."""
    agents_dir = root / ".agents"
    if not agents_dir.is_dir():
        return False

    context_dirs = {
        output_dir.resolve(),
        (root / ".agents" / "context").resolve(),
        (root / ".agent" / "context").resolve(),
    }
    seen = False
    for child in agents_dir.iterdir():
        seen = True
        if child.resolve() not in context_dirs:
            return False
    return seen


def stabilize_capabilities_for_context_pack(
    capabilities: list[CapabilityResult],
    root: Path,
    output_dir: Path,
) -> list[CapabilityResult]:
    """Hide generated-only `.agents/` signals so rebuilds stay byte-identical."""
    if not agents_dir_contains_only_generated_context(root, output_dir):
        return capabilities

    stabilized: list[CapabilityResult] = []
    for result in capabilities:
        if result.label in {"Agent assets", "Generated agent context"}:
            if result.label == "Agent assets":
                stabilized.append(CapabilityResult(STATUS_INFO, "Agent assets", "not detected"))
            continue
        stabilized.append(result)
    return stabilized
