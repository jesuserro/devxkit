"""Static, conservative Make target classification for commands.md."""

from __future__ import annotations

RISKY_TARGET_DENYLIST: frozenset[str] = frozenset(
    {
        "apply",
        "backup",
        "clean",
        "deploy",
        "destroy",
        "docker-down",
        "docker-up",
        "install",
        "load",
        "migrate",
        "mise-install",
        "publish",
        "push",
        "release",
        "reset",
        "restore",
        "secrets-check",
        "secrets-check-ci",
        "seed",
        "update",
    }
)

SAFE_TARGET_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Project validation", ("agent-validate-changed", "devxkit-check", "docs-check")),
    ("Project tests", ("pytest", "test", "test-ci", "test-devxkit", "test-fast")),
    ("Project linting", ("format-check", "lint", "lint-actions", "mypy", "test-lint", "typecheck")),
    ("Documentation checks", ("bats-docs", "bats-system")),
)

HUMAN_ONLY_CATEGORIES = ("install/update/apply/deploy/release/secrets/restore/migrate",)


def filter_simple_make_targets(targets: tuple[str, ...]) -> tuple[str, ...]:
    """Keep only simple target names suitable for safe command hints."""
    simple: set[str] = set()
    for target in targets:
        if not target:
            continue
        if any(token in target for token in ("%", "/", "$", "?", "*", "[")):
            continue
        if any(part.startswith(".") for part in target.split(".")):
            continue
        simple.add(target)
    return tuple(sorted(simple))


def classify_safe_make_targets(
    make_targets: tuple[str, ...],
    *,
    exclude_make_commands: frozenset[str] = frozenset(),
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return non-empty categories with sorted safe targets present in the Makefile."""
    simple = set(filter_simple_make_targets(make_targets))
    categories: list[tuple[str, tuple[str, ...]]] = []
    for title, allowlist in SAFE_TARGET_CATEGORIES:
        found = tuple(
            sorted(
                target
                for target in allowlist
                if target in simple and f"make {target}" not in exclude_make_commands
            )
        )
        if found:
            categories.append((title, found))
    return tuple(categories)


def detect_risky_targets(make_targets: tuple[str, ...]) -> tuple[str, ...]:
    """Return risky Makefile targets that were detected and intentionally excluded."""
    simple = filter_simple_make_targets(make_targets)
    return tuple(sorted(target for target in simple if target in RISKY_TARGET_DENYLIST))
