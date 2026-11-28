"""Explicit, portable multi-repository inventory for GitNexus operations.

The inventory is a user-owned TOML file; DevXKit never discovers repositories,
never reads the GitNexus registry for scope and ships no host paths.

Resolution order: ``--inventory PATH`` > ``$DEVXKIT_REPOS_FILE`` >
``${XDG_CONFIG_HOME:-~/.config}/devxkit/repos.toml``.

```toml
schema_version = 1

[[repos]]
name = "devxkit"
path = "~/src/devxkit"     # "~" expanded; relative paths resolve against this file
branch = "main"         # optional: refresh refuses another current branch
upstream = "origin/main"  # optional: refresh requires HEAD == this local ref (no fetch)
```
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..compat import product_env

INVENTORY_ENV = "DEVXKIT_REPOS_FILE"
INVENTORY_SCHEMA_VERSION = 1
MAX_REPOS = 100
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# Local ref names only (e.g. "origin/main"): no options, ranges, revisions or "@{}".
UPSTREAM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,199}$")


class InventoryError(ValueError):
    """Inventory missing, unreadable or invalid (usage error, exit 2)."""


@dataclass(frozen=True, slots=True)
class RepoEntry:
    name: str
    path: Path
    branch: str | None
    upstream: str | None = None


@dataclass(frozen=True, slots=True)
class RepoInventory:
    source: Path
    repos: tuple[RepoEntry, ...]

    def select(self, names: list[str] | None) -> tuple[RepoEntry, ...]:
        """All entries (declared order) or the named ones in request order."""
        if not names:
            return self.repos
        by_name = {repo.name: repo for repo in self.repos}
        unknown = [name for name in names if name not in by_name]
        if unknown:
            raise InventoryError(f"repository not in inventory {self.source}: {', '.join(unknown)}")
        seen: list[str] = []
        for name in names:
            if name not in seen:
                seen.append(name)
        return tuple(by_name[name] for name in seen)


def default_inventory_path(env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    explicit = product_env(environ, INVENTORY_ENV).strip()
    if explicit:
        return Path(explicit).expanduser()
    config_home = environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    canonical = base / "devxkit" / "repos.toml"
    legacy = base / "devx" / "repos.toml"
    return (
        canonical
        if canonical.exists() or canonical.is_symlink() or not legacy.is_file()
        else legacy
    )


def load_inventory(
    path: Path | None = None, *, env: Mapping[str, str] | None = None
) -> RepoInventory:
    source = (path or default_inventory_path(env)).expanduser()
    if not source.is_file():
        raise InventoryError(
            f"repository inventory not found: {source} "
            f"(pass --inventory PATH or set {INVENTORY_ENV}; repositories are never discovered)"
        )
    try:
        data = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise InventoryError(f"cannot read repository inventory {source}: {error}") from None
    return parse_inventory(data, source)


def parse_inventory(data: Mapping[str, object], source: Path) -> RepoInventory:
    version = data.get("schema_version")
    if version != INVENTORY_SCHEMA_VERSION:
        raise InventoryError(
            f"{source}: schema_version must be {INVENTORY_SCHEMA_VERSION}, got {version!r}"
        )
    unknown_keys = sorted(set(data) - {"schema_version", "repos"})
    if unknown_keys:
        raise InventoryError(f"{source}: unknown top-level keys: {', '.join(unknown_keys)}")
    raw_repos = data.get("repos")
    if not isinstance(raw_repos, list) or not raw_repos:
        raise InventoryError(f"{source}: [[repos]] must list at least one repository")
    if len(raw_repos) > MAX_REPOS:
        raise InventoryError(f"{source}: at most {MAX_REPOS} repositories are supported")

    base = source.resolve().parent
    entries: list[RepoEntry] = []
    names: set[str] = set()
    paths: dict[Path, str] = {}
    for index, raw in enumerate(raw_repos, start=1):
        where = f"{source}: repos[{index}]"
        if not isinstance(raw, dict):
            raise InventoryError(f"{where} must be a table")
        extra = sorted(set(raw) - {"name", "path", "branch", "upstream"})
        if extra:
            raise InventoryError(f"{where}: unknown keys: {', '.join(extra)}")
        name = raw.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise InventoryError(f"{where}: name must match {NAME_RE.pattern}")
        if name in names:
            raise InventoryError(f"{where}: duplicate name {name!r}")
        raw_path = raw.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise InventoryError(f"{where}: path must be a non-empty string")
        branch = raw.get("branch")
        if branch is not None and (not isinstance(branch, str) or not branch.strip()):
            raise InventoryError(f"{where}: branch must be a non-empty string when set")
        upstream = raw.get("upstream")
        if upstream is not None and (
            not isinstance(upstream, str)
            or not UPSTREAM_RE.match(upstream)
            or ".." in upstream
            or upstream.endswith(("/", ".lock"))
        ):
            raise InventoryError(f"{where}: upstream must be a local ref name like origin/main")
        expanded = Path(raw_path).expanduser()
        resolved = (expanded if expanded.is_absolute() else base / expanded).resolve()
        if resolved in paths:
            raise InventoryError(
                f"{where}: path duplicates repository {paths[resolved]!r} ({resolved})"
            )
        names.add(name)
        paths[resolved] = name
        entries.append(RepoEntry(name=name, path=resolved, branch=branch, upstream=upstream))
    return RepoInventory(source=source.resolve(), repos=tuple(entries))
