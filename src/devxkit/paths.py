"""Conservative WorkstationKit and legacy Dotfiles path resolution."""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from .compat import product_env

WORKSTATIONKIT_ROOT_ENV = "WORKSTATIONKIT_ROOT"
COMPATIBILITY_ROOT_ENVS = ("DOTFILES_ROOT", "DOTFILES_DIR", "DOTFILES_SOURCE")


class DotfilesRootError(RuntimeError):
    """Raised when a workstation root or retired Dotfiles backend is unavailable."""


def _default_workstationkit_root() -> Path:
    """Return the canonical optional WorkstationKit checkout location."""
    return Path.home() / "workstationkit"


def _root_override(
    environ: Mapping[str, str],
    compatibility_envs: Sequence[str],
) -> str:
    """Resolve canonical then documented compatibility root inputs."""
    canonical = environ.get(WORKSTATIONKIT_ROOT_ENV, "").strip()
    if canonical:
        return canonical

    product_bridge = product_env(environ, "DEVXKIT_DOTFILES_ROOT").strip()
    if product_bridge:
        return product_bridge

    for name in compatibility_envs:
        value = environ.get(name, "").strip()
        if value:
            return value
    return ""


def _uses_legacy_compatibility_override(environ: Mapping[str, str]) -> bool:
    """Return whether discovery selected an explicit non-WorkstationKit bridge."""
    if environ.get(WORKSTATIONKIT_ROOT_ENV, "").strip():
        return False
    if product_env(environ, "DEVXKIT_DOTFILES_ROOT").strip():
        return True
    return any(environ.get(name, "").strip() for name in COMPATIBILITY_ROOT_ENVS)


def resolve_workstationkit_root(
    environ: Mapping[str, str] | None = None,
    *,
    compatibility_envs: Sequence[str] = COMPATIBILITY_ROOT_ENVS,
) -> Path:
    """Resolve the canonical workstation root without validating retired backends.

    ``WORKSTATIONKIT_ROOT`` always wins. The old product and generic Dotfiles
    variables remain read-only discovery bridges during migration. No caller
    silently falls back to the removed ``~/dotfiles`` checkout.
    """
    effective_environ = os.environ if environ is None else environ
    override = _root_override(effective_environ, compatibility_envs)
    root = (
        Path(override).expanduser().resolve()
        if override
        else _default_workstationkit_root().resolve()
    )
    if not root.is_dir():
        raise DotfilesRootError(
            "WorkstationKit root not found: "
            f"{root}. Set {WORKSTATIONKIT_ROOT_ENV} to the canonical checkout "
            "(normally ~/workstationkit)."
        )
    return root


def maybe_workstationkit_root(
    environ: Mapping[str, str] | None = None,
    *,
    compatibility_envs: Sequence[str] = COMPATIBILITY_ROOT_ENVS,
) -> Path | None:
    """Return the discovered workstation root, or ``None`` when it is absent."""
    try:
        return resolve_workstationkit_root(environ, compatibility_envs=compatibility_envs)
    except DotfilesRootError:
        return None


def resolve_dotfiles_root(
    environ: Mapping[str, str] | None = None,
    *,
    required_script: str = "profile-current.sh",
) -> Path:
    """Resolve a root and validate the explicitly retained legacy backend.

    This public Python interface is retained for the ``dotfiles`` and ``profile``
    compatibility commands. WorkstationKit is Nix/Home Manager based and does
    not provide the retired shell backend, so the commands fail closed unless
    an explicit compatibility checkout supplies it.
    """
    effective_environ = os.environ if environ is None else environ
    root = resolve_workstationkit_root(effective_environ)
    if not _uses_legacy_compatibility_override(effective_environ):
        raise DotfilesRootError(
            "retired Dotfiles backend is unavailable for canonical WorkstationKit root: "
            f"{root}. WorkstationKit uses Nix/Home Manager; use its documentation for "
            "workstation changes. The public devxkit dotfiles/profile names are "
            "compatibility interfaces and never run the old mutation flow on WorkstationKit."
        )
    script = root / "scripts" / required_script
    if not script.is_file():
        raise DotfilesRootError(
            "retired Dotfiles backend is unavailable: required script not found: "
            f"{script}. WorkstationKit uses Nix/Home Manager and does not provide "
            "scripts/profile-current.sh, bin/dotfiles-update, or the old Chezmoi/mise "
            "Make targets; use the WorkstationKit documentation for workstation changes."
        )
    if not os.access(script, os.X_OK):
        raise DotfilesRootError(f"legacy Dotfiles profile script is not executable: {script}")
    return root


def maybe_dotfiles_root(
    environ: Mapping[str, str] | None = None,
    *,
    required_script: str = "profile-current.sh",
) -> Path | None:
    """Return a valid explicitly retained legacy Dotfiles backend when present."""
    try:
        return resolve_dotfiles_root(environ, required_script=required_script)
    except DotfilesRootError:
        return None


def resolve_profile_script(name: str) -> tuple[Path, Path]:
    """Return the validated compatibility root and requested profile script."""
    root = resolve_dotfiles_root(required_script=name)
    return root, root / "scripts" / name
