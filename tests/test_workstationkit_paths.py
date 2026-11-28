from __future__ import annotations

import stat
from pathlib import Path

import pytest

from devxkit.paths import (
    DotfilesRootError,
    maybe_workstationkit_root,
    resolve_dotfiles_root,
    resolve_workstationkit_root,
)


def _directory(path: Path) -> Path:
    path.mkdir(parents=True)
    return path


def _legacy_backend(path: Path) -> Path:
    script = path / "scripts" / "profile-current.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return path


def test_workstationkit_root_has_canonical_precedence(tmp_path: Path) -> None:
    canonical = _directory(tmp_path / "canonical")
    product = _directory(tmp_path / "product")
    generic = _directory(tmp_path / "generic")

    root = resolve_workstationkit_root(
        {
            "WORKSTATIONKIT_ROOT": str(canonical),
            "DEVXKIT_DOTFILES_ROOT": str(product),
            "DOTFILES_ROOT": str(generic),
        }
    )

    assert root == canonical.resolve()


def test_product_bridge_precedes_generic_compatibility_inputs(tmp_path: Path) -> None:
    product = _directory(tmp_path / "product")
    old_product = _directory(tmp_path / "old-product")
    generic = _directory(tmp_path / "generic")

    assert (
        resolve_workstationkit_root(
            {
                "DEVXKIT_DOTFILES_ROOT": str(product),
                "DEVX_DOTFILES_ROOT": str(old_product),
                "DOTFILES_ROOT": str(generic),
            }
        )
        == product.resolve()
    )
    assert (
        resolve_workstationkit_root(
            {
                "DEVX_DOTFILES_ROOT": str(old_product),
                "DOTFILES_ROOT": str(generic),
            }
        )
        == old_product.resolve()
    )


@pytest.mark.parametrize("name", ["DOTFILES_ROOT", "DOTFILES_DIR", "DOTFILES_SOURCE"])
def test_documented_generic_compatibility_inputs_are_retained(
    tmp_path: Path,
    name: str,
) -> None:
    compatibility_root = _directory(tmp_path / name.lower())

    assert resolve_workstationkit_root({name: str(compatibility_root)}) == (
        compatibility_root.resolve()
    )


def test_default_is_workstationkit_and_never_old_dotfiles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workstationkit = _directory(tmp_path / "workstationkit")
    _directory(tmp_path / "dotfiles")
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "WORKSTATIONKIT_ROOT",
        "DEVXKIT_DOTFILES_ROOT",
        "DEVX_DOTFILES_ROOT",
        "DOTFILES_ROOT",
        "DOTFILES_DIR",
        "DOTFILES_SOURCE",
    ):
        monkeypatch.delenv(name, raising=False)

    assert resolve_workstationkit_root() == workstationkit.resolve()


def test_missing_default_does_not_fall_back_to_old_dotfiles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _directory(tmp_path / "dotfiles")
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "WORKSTATIONKIT_ROOT",
        "DEVXKIT_DOTFILES_ROOT",
        "DEVX_DOTFILES_ROOT",
        "DOTFILES_ROOT",
        "DOTFILES_DIR",
        "DOTFILES_SOURCE",
    ):
        monkeypatch.delenv(name, raising=False)

    assert maybe_workstationkit_root() is None
    with pytest.raises(DotfilesRootError, match="workstationkit"):
        resolve_workstationkit_root()


def test_workstationkit_root_never_authorizes_retired_backend(tmp_path: Path) -> None:
    # Even a stray legacy-named script must not authorize the canonical root.
    root = _legacy_backend(tmp_path / "workstationkit")

    with pytest.raises(DotfilesRootError) as error:
        resolve_dotfiles_root({"WORKSTATIONKIT_ROOT": str(root)})

    message = str(error.value)
    assert "retired Dotfiles backend is unavailable" in message
    assert "Nix/Home Manager" in message
    assert "never run the old mutation flow on WorkstationKit" in message


def test_explicit_legacy_backend_override_preserves_compatibility(tmp_path: Path) -> None:
    root = _legacy_backend(tmp_path / "legacy")

    assert resolve_dotfiles_root({"DEVXKIT_DOTFILES_ROOT": str(root)}) == root.resolve()
