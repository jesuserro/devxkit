"""Astral tooling ownership: ty/ruff/pytest live in the tools/devxkit uv project."""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

DEVXKIT_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = DEVXKIT_ROOT / "pyproject.toml"
UV_LOCK = DEVXKIT_ROOT / "uv.lock"


def _toml_text() -> str:
    return PYPROJECT.read_text(encoding="utf-8")


def test_dev_dependency_group_includes_astral_tooling() -> None:
    text = _toml_text()
    pins = tomllib.loads(text)["dependency-groups"]["dev"]
    locked = {p["name"]: p["version"] for p in tomllib.loads(UV_LOCK.read_text())["package"]}
    for name in ("ruff", "ty", "pytest"):
        assert f"{name}=={locked[name]}" in pins
    assert "[dependency-groups]" in text
    assert re.search(r"^dev\s*=\s*\[", text, re.M)


def test_ty_src_scope_is_product_code_only() -> None:
    text = _toml_text()
    assert "[tool.ty.src]" in text
    assert 'include = ["src"]' in text


def test_uv_lock_contains_ty_and_passes_check() -> None:
    assert UV_LOCK.is_file()
    lock = UV_LOCK.read_text(encoding="utf-8")
    assert re.search(r'^name = "ty"$', lock, re.M)
    completed = subprocess.run(
        ["uv", "lock", "--check"],
        cwd=DEVXKIT_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_ty_check_passes_on_src() -> None:
    completed = subprocess.run(
        ["uv", "run", "--locked", "ty", "check"],
        cwd=DEVXKIT_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
