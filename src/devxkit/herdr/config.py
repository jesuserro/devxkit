"""Bounded, user-owned Herdr cockpit preferences (session and display aliases).

One small TOML file supplies every portable Herdr preference DevXKit consumes:
the canonical server session name and compact display aliases for canonical
Git repository families. DevXKit never discovers servers or repositories, so
this file is the only local preference authority; absence of the file is a
normal, fully working default (default socket, generic labels).

Resolution: ``--session`` on the command line wins; then
``$DEVXKIT_HERDR_SESSION``; then ``[herdr] session`` here; then the default
socket. File location: ``$DEVXKIT_HERDR_CONFIG`` or
``${XDG_CONFIG_HOME:-~/.config}/devxkit/herdr.toml``.

```toml
schema_version = 1

[herdr]
session = "engineering"          # optional named Herdr server session

[[space]]
path  = "~/src/example-api"     # absolute or ~ path: canonical checkout of one Git family
label = "api"                   # compact display alias (labels only)
```

Aliases bind to the exact canonical Git family: the configured ``path`` is
expanded and resolved to its real path and must equal the family's canonical
checkout (the parent of the common Git dir). Branch names, worktree basenames,
guessed remotes and labels alone are never identity. The parsed file is
validated fail-closed; a broken preference never silently degrades to defaults.
The file is read as a bounded regular file (``MAX_CONFIG_BYTES``); FIFOs,
devices and oversized files are refused. An explicitly requested file
(``$DEVXKIT_HERDR_CONFIG`` or a ``path`` argument) must exist; only the absent
default location is a normal empty configuration. Space paths must be absolute
or start with ``~``: relative paths are refused instead of guessed.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..compat import product_env
from .distribution import HerdrDistributionError
from .panes import SESSION_NAME_RE

HERDR_CONFIG_ENV = "DEVXKIT_HERDR_CONFIG"
HERDR_SESSION_ENV = "DEVXKIT_HERDR_SESSION"
HERDR_CONFIG_SCHEMA_VERSION = 1
MAX_SPACES = 100
MAX_CONFIG_BYTES = 64 * 1024
# Compact, tab-safe alias: no spaces, slashes, control characters or quotes.
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,23}\Z")


@dataclass(frozen=True, slots=True)
class HerdrConfig:
    """Validated local preferences; empty values mean "no preference"."""

    source: Path
    session: str | None = None
    aliases: Mapping[str, str] = field(default_factory=dict)

    def display_alias(self, canonical_checkout: str) -> str | None:
        """The configured display alias for one canonical checkout real path."""
        return self.aliases.get(canonical_checkout)


def default_config_path(env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    explicit = product_env(environ, HERDR_CONFIG_ENV).strip()
    if explicit:
        return Path(explicit).expanduser()
    config_home = environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return base / "devxkit" / "herdr.toml"


def session_from_env(env: Mapping[str, str] | None = None) -> str | None:
    """The raw ``$DEVXKIT_HERDR_SESSION`` value, or ``None`` when unset."""
    environ = os.environ if env is None else env
    raw = product_env(environ, HERDR_SESSION_ENV).strip()
    return raw or None


def _read_bounded(source: Path) -> str:
    """Read one regular file of bounded size; refuse FIFOs, devices and symlink tricks."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except OSError as error:
        raise HerdrDistributionError(f"cannot open Herdr preferences {source}: {error}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise HerdrDistributionError(f"{source}: Herdr preferences must be a regular file")
        if info.st_size > MAX_CONFIG_BYTES:
            raise HerdrDistributionError(
                f"{source}: Herdr preferences exceed {MAX_CONFIG_BYTES} bytes"
            )
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as error:
        raise HerdrDistributionError(f"cannot read Herdr preferences {source}: {error}") from None
    finally:
        os.close(fd)
    if len(raw) > MAX_CONFIG_BYTES:
        raise HerdrDistributionError(f"{source}: Herdr preferences exceed {MAX_CONFIG_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise HerdrDistributionError(f"cannot read Herdr preferences {source}: {error}") from None


def load_herdr_config(
    path: Path | None = None, *, env: Mapping[str, str] | None = None
) -> HerdrConfig:
    """Load the preference file.

    Only the absent *default* location is an empty config; a file the caller
    requested explicitly (argument or ``$DEVXKIT_HERDR_CONFIG``) must exist.
    """
    environ = os.environ if env is None else env
    requested = path is not None or bool(product_env(environ, HERDR_CONFIG_ENV).strip())
    source = (path or default_config_path(environ)).expanduser()
    if not os.path.lexists(source):
        if requested:
            raise HerdrDistributionError(f"requested Herdr preferences not found: {source}")
        return HerdrConfig(source=source)
    try:
        data = tomllib.loads(_read_bounded(source))
    except tomllib.TOMLDecodeError as error:
        raise HerdrDistributionError(f"cannot parse Herdr preferences {source}: {error}") from None
    return parse_herdr_config(data, source)


def parse_herdr_config(data: Mapping[str, object], source: Path) -> HerdrConfig:
    version = data.get("schema_version")
    if type(version) is not int or version != HERDR_CONFIG_SCHEMA_VERSION:
        raise HerdrDistributionError(
            f"{source}: schema_version must be {HERDR_CONFIG_SCHEMA_VERSION}, got {version!r}"
        )
    unknown = sorted(set(data) - {"schema_version", "herdr", "space"})
    if unknown:
        raise HerdrDistributionError(f"{source}: unknown top-level keys: {', '.join(unknown)}")

    session: str | None = None
    herdr = data.get("herdr")
    if herdr is not None:
        if not isinstance(herdr, dict):
            raise HerdrDistributionError(f"{source}: [herdr] must be a table")
        extra = sorted(set(herdr) - {"session"})
        if extra:
            raise HerdrDistributionError(f"{source}: [herdr] unknown keys: {', '.join(extra)}")
        raw_session = herdr.get("session")
        if raw_session is not None:
            if not isinstance(raw_session, str) or not SESSION_NAME_RE.match(raw_session):
                raise HerdrDistributionError(
                    f"{source}: [herdr] session must be a Herdr session name"
                )
            session = raw_session

    raw_spaces = data.get("space", [])
    if not isinstance(raw_spaces, list):
        raise HerdrDistributionError(f"{source}: [[space]] must be a list of tables")
    if len(raw_spaces) > MAX_SPACES:
        raise HerdrDistributionError(f"{source}: at most {MAX_SPACES} spaces are supported")

    aliases: dict[str, str] = {}
    by_label: dict[str, str] = {}
    for index, raw in enumerate(raw_spaces, start=1):
        where = f"{source}: space[{index}]"
        if not isinstance(raw, dict):
            raise HerdrDistributionError(f"{where} must be a table")
        extra = sorted(set(raw) - {"path", "label"})
        if extra:
            raise HerdrDistributionError(f"{where}: unknown keys: {', '.join(extra)}")
        raw_path = raw.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise HerdrDistributionError(f"{where}: path must be a non-empty string")
        label = raw.get("label")
        if not isinstance(label, str) or not ALIAS_RE.match(label):
            raise HerdrDistributionError(
                f"{where}: label must match {ALIAS_RE.pattern} (compact, no spaces or slashes)"
            )
        expanded = Path(raw_path).expanduser()
        if not expanded.is_absolute():
            raise HerdrDistributionError(
                f"{where}: path must be absolute or start with '~', got {raw_path!r}"
            )
        canonical = os.path.realpath(expanded)
        if canonical in aliases:
            raise HerdrDistributionError(f"{where}: duplicate path for {raw_path}")
        if label in by_label:
            raise HerdrDistributionError(
                f"{where}: duplicate label {label!r} (also bound to {by_label[label]}); "
                "one label may not name two repository families"
            )
        aliases[canonical] = label
        by_label[label] = raw_path
    return HerdrConfig(source=source, session=session, aliases=aliases)
