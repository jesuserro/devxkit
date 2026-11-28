"""Repository-level presence signals."""

from .models import ContextConfig


def inspect_repo(config: ContextConfig, profile: str | None) -> tuple[str, tuple[str, ...]]:
    root = config.project_root
    warnings: list[str] = []
    if config.project_config is None:
        warnings.append(".project.toml is missing; context defaults were used")
    if not (root / "pyproject.toml").is_file():
        warnings.append("pyproject.toml is missing")
    if not (root / "Makefile").is_file():
        warnings.append("Makefile is missing")
    if not (root / "tests").is_dir():
        warnings.append("tests directory is missing")
    if not (root / "README.md").is_file():
        warnings.append("README.md is missing")
    if profile is None:
        warnings.append("profile detection failed or returned unknown")

    compose = next(
        (name for name in ("compose.yaml", "docker-compose.yml") if (root / name).is_file()),
        None,
    )
    lines = [
        "# Repository",
        "",
        f"- Root: `{root}`",
        f"- Project name: `{config.project_name}`",
        f"- .project.toml: {'yes' if config.project_config else 'no'}",
        f"- pyproject.toml: {'yes' if (root / 'pyproject.toml').is_file() else 'no'}",
        f"- Makefile: {'yes' if (root / 'Makefile').is_file() else 'no'}",
        f"- README.md: {'yes' if (root / 'README.md').is_file() else 'no'}",
        f"- tests/: {'yes' if (root / 'tests').is_dir() else 'no'}",
        f"- Dockerfile: {'yes' if (root / 'Dockerfile').is_file() else 'no'}",
        f"- Compose: {compose or 'no'}",
        f"- Active profile: {profile or 'unknown'}",
    ]
    return "\n".join(lines) + "\n", tuple(warnings)
