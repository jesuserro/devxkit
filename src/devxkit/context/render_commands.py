"""Conservative command hints derived from static Makefile parsing."""

from .command_detection import (
    HUMAN_ONLY_CATEGORIES,
    classify_safe_make_targets,
    detect_risky_targets,
)
from .models import EMPTY_COMMAND_DECLARATIONS, CommandDeclarations


def _declared_make_commands(declarations: CommandDeclarations) -> frozenset[str]:
    return frozenset(command for command in declarations.safe if command.startswith("make "))


def render_commands(
    make_targets: tuple[str, ...],
    *,
    has_makefile: bool,
    declarations: CommandDeclarations = EMPTY_COMMAND_DECLARATIONS,
) -> str:
    lines = [
        "# Commands",
        "",
        "Static conservative detection. Commands are not executed to build this list.",
        "These are safe candidates only; read `agent.md` and project docs before running anything.",
        "",
        "## Safe devxkit commands",
        "",
        "- `devxkit context build --dry-run`",
        "",
    ]

    if declarations.safe:
        lines.extend(
            [
                "## Project-declared safe commands",
                "",
                "Safe candidates only; not automatic authorization for agents.",
                "",
            ]
        )
        lines.extend(f"- `{command}`" for command in declarations.safe)
        lines.append("")

    if declarations.human_only:
        lines.extend(
            [
                "## Project-declared human-only commands",
                "",
                "Require explicit human instruction; agents must not run these.",
                "",
            ]
        )
        lines.extend(f"- `{command}`" for command in declarations.human_only)
        lines.append("")

    if declarations.rejected:
        lines.extend(["## Rejected project command declarations", ""])
        lines.extend(f"- `{command}` — {reason}" for command, reason in declarations.rejected)
        lines.append("")

    exclude_make_commands = _declared_make_commands(declarations)
    makefile_categories = (
        classify_safe_make_targets(
            make_targets,
            exclude_make_commands=exclude_make_commands,
        )
        if has_makefile
        else ()
    )

    lines.extend(["## Makefile-detected safe commands", ""])
    if not has_makefile:
        lines.extend(["No Makefile detected.", ""])
    elif makefile_categories:
        for title, targets in makefile_categories:
            lines.extend([f"### {title}", ""])
            lines.extend(f"- `make {target}`" for target in targets)
            lines.append("")
    else:
        lines.extend(["No safe Make targets detected in the Makefile.", ""])

    if has_makefile:
        risky = detect_risky_targets(make_targets)
        if risky:
            lines.extend(["## Excluded risky targets detected", ""])
            lines.extend(f"- `{target}`" for target in risky)
            lines.append("")

    lines.extend(
        [
            "## Human-only / excluded command categories",
            "",
            "The following command categories are intentionally not listed as safe:",
            ", ".join(HUMAN_ONLY_CATEGORIES),
            "",
            "## Notes",
            "",
            "- Verify commands before running mutating operations.",
            "- Prefer project docs and `agent.md` over assumptions.",
            "- Listed commands are not absolute authorization for agents.",
        ]
    )
    if declarations.notes:
        lines.extend(f"- {note.rstrip('.')}." for note in declarations.notes)
    lines.append("")
    return "\n".join(lines)
