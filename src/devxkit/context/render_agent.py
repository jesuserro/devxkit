"""Agent-first guidance for generated context packs."""


def render_agent() -> str:
    return """# Agent context

## How to use this pack

- Start with README.md.
- Read repo.md for project structure and facts.
- Read commands.md before running checks.
- Prefer dry-run commands first.

## Safety rules

- Do not run mutating commands unless explicitly instructed.
- Do not run secrets commands that decrypt real secrets.
- Do not run Chezmoi apply.
- Do not run git operations unless explicitly instructed.

## Regeneration

- `devxkit context build --dry-run`
- `devxkit context build`
"""
