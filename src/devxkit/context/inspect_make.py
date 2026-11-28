"""Conservative Make target discovery without executing Make."""

import re
from pathlib import Path

TARGET_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*(?:\s+[A-Za-z0-9][A-Za-z0-9_.-]*)*):")
INCLUDE_LINE = re.compile(r"^-?include\s+(.+)$")
CATEGORY_PREFIXES = (
    ("profile", ("profile",)),
    ("devxkit", ("devxkit", "agent-context")),
    ("bats", ("bats",)),
    ("secrets", ("secret",)),
    ("update", ("update",)),
    ("ai", ("ai", "agent", "mcp")),
    ("docs", ("docs", "doc")),
    ("docker", ("docker", "compose", "excalidraw")),
)
ADOPTION_TARGETS = ("agent-context", "db-snapshot", "devxkit-doctor")


def parse_make_targets(content: str) -> tuple[str, ...]:
    targets: set[str] = set()
    for line in content.splitlines():
        match = TARGET_LINE.match(line)
        if match:
            targets.update(match.group(1).split())
    return tuple(sorted(targets))


def _path_within_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def discover_first_level_make_includes(
    root: Path, makefile_content: str | None = None
) -> tuple[Path, ...]:
    """Return Make fragments included directly from the root Makefile."""
    makefile = root / "Makefile"
    if not makefile.is_file():
        return ()
    root_resolved = root.resolve()
    if makefile_content is None:
        try:
            makefile_content = makefile.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ()
    discovered: list[Path] = []
    for line in makefile_content.splitlines():
        match = INCLUDE_LINE.match(line)
        if not match:
            continue
        for name in match.group(1).split():
            if "$" in name:
                continue
            if any(token in name for token in ("*", "?", "[")):
                for candidate in sorted(root.glob(name)):
                    if candidate.is_file() and _path_within_root(candidate, root_resolved):
                        discovered.append(candidate.resolve())
                continue
            candidate = (root / name).resolve()
            if candidate.is_file() and _path_within_root(candidate, root_resolved):
                discovered.append(candidate)
    return tuple(dict.fromkeys(discovered))


def collect_make_targets_from_root(root: Path) -> set[str]:
    """Collect targets from the root Makefile and simple first-level includes."""
    makefile = root / "Makefile"
    if not makefile.is_file():
        return set()
    files = [makefile, *discover_first_level_make_includes(root)]
    targets: set[str] = set()
    for path in files:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        targets.update(parse_make_targets(content))
    return targets


def _target_category(target: str) -> str:
    for category, prefixes in CATEGORY_PREFIXES:
        if target.startswith(prefixes):
            return category
    return "other"


def inspect_make(root: Path) -> tuple[str, tuple[str, ...]]:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return "# Make\n\nMakefile present: no\n", ()

    included = discover_first_level_make_includes(root)
    targets = collect_make_targets_from_root(root)
    lines = [
        "# Make",
        "",
        "Makefile present: yes",
        "",
        "Targets are listed statically; Make was not executed and conditionals were not evaluated.",
        "",
        "## Included fragments",
        "",
    ]
    if included:
        for path in included:
            try:
                relative = path.relative_to(root.resolve())
                lines.append(f"- `{relative.as_posix()}`")
            except ValueError:
                lines.append(f"- `{path.name}`")
    else:
        lines.append("No simple first-level fragments detected.")
    grouped = {
        category: tuple(
            sorted(target for target in targets if _target_category(target) == category)
        )
        for category in (*[item[0] for item in CATEGORY_PREFIXES], "other")
    }
    for category, category_targets in grouped.items():
        if not category_targets:
            continue
        lines.extend(("", f"## {category.title()}", ""))
        lines.extend(f"- `{target}`" for target in category_targets)
    if not targets:
        lines.extend(("", "No simple targets detected."))
    return "\n".join(lines) + "\n", tuple(sorted(targets))
