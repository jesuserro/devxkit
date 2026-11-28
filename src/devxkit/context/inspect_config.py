"""Presence-only configuration inspection."""

from pathlib import Path

ENV_EXAMPLE_FILES = (".env.example", ".env-example")

CONFIG_FILES = (
    ".project.toml",
    "pyproject.toml",
    "uv.lock",
    "compose.yaml",
    "docker-compose.yml",
    "Dockerfile",
    *ENV_EXAMPLE_FILES,
    ".env",
    "mise.toml",
)


def env_example_present(root: Path) -> bool:
    """Return whether a recognized env example file exists."""
    return any((root / filename).is_file() for filename in ENV_EXAMPLE_FILES)


def inspect_config(root: Path) -> tuple[str, tuple[str, ...]]:
    warnings: list[str] = []
    env_present = (root / ".env").is_file()
    if env_present and not env_example_present(root):
        warnings.append(".env is present without .env.example or .env-example")
    sops_files = sorted(path.name for path in root.glob("*.sops.yaml") if path.is_file())
    workflows = root / ".github" / "workflows"
    lines = ["# Configuration", ""]
    for filename in CONFIG_FILES:
        lines.append(f"- {filename} present: {'yes' if (root / filename).exists() else 'no'}")
    lines.append(f"- .github/workflows/ present: {'yes' if workflows.is_dir() else 'no'}")
    lines.append(f"- SOPS files: {', '.join(sops_files) if sops_files else 'none'}")
    return "\n".join(lines) + "\n", tuple(warnings)
