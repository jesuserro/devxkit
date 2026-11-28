"""Conservative path resolution for the dotfiles repository."""

import os
from collections.abc import Mapping
from pathlib import Path

from .compat import product_env


class DotfilesRootError(RuntimeError):
    """Raised when devxkit cannot find a required dotfiles script."""


def _default_dotfiles_root() -> Path:
    """Return the conventional optional dotfiles checkout location."""
    return Path.home() / "dotfiles"


def resolve_dotfiles_root(
    environ: Mapping[str, str] | None = None,
    *,
    required_script: str = "profile-current.sh",
) -> Path:
    """Resolve and validate the dotfiles root without consulting the current directory."""
    effective_environ = os.environ if environ is None else environ
    override = (
        product_env(effective_environ, "DEVXKIT_DOTFILES_ROOT").strip()
        or effective_environ.get("DOTFILES_ROOT", "").strip()
    )
    root = Path(override).expanduser().resolve() if override else _default_dotfiles_root().resolve()
    script = root / "scripts" / required_script
    if not script.is_file():
        raise DotfilesRootError(f"dotfiles root is invalid: required script not found: {script}")
    if not os.access(script, os.X_OK):
        raise DotfilesRootError(f"dotfiles profile script is not executable: {script}")
    return root


def maybe_dotfiles_root(
    environ: Mapping[str, str] | None = None,
    *,
    required_script: str = "profile-current.sh",
) -> Path | None:
    """Return the dotfiles root only when it is explicitly configured and valid.

    Standalone DevXKit commands use this so that an absent or retired Dotfiles
    checkout is reported as informational rather than a hard failure.
    """
    effective_environ = os.environ if environ is None else environ
    has_explicit_override = bool(
        product_env(effective_environ, "DEVXKIT_DOTFILES_ROOT").strip()
        or effective_environ.get("DOTFILES_ROOT", "").strip()
    )
    if not has_explicit_override and not _default_dotfiles_root().resolve().is_dir():
        return None
    try:
        return resolve_dotfiles_root(environ, required_script=required_script)
    except DotfilesRootError:
        return None


def resolve_profile_script(name: str) -> tuple[Path, Path]:
    """Return the validated dotfiles root and requested profile script."""
    root = resolve_dotfiles_root(required_script=name)
    return root, root / "scripts" / name
