"""Declared distributed-worker profiles (``[devxkit.workers]``), strictly validated.

The profile list is an explicit allowlist, mirroring the routing policy:
only a declared profile can be named by any ``devxkit workers`` command, and
a profile is exactly one transport — ``local`` (a native subprocess in an
exact checkout path on this machine) or ``ssh`` (the existing system SSH
client against one explicit host alias). There is no discovery, no scanning,
no daemon, no listener, no secret distribution and no launch: profiles only
describe what an explicitly requested, bounded, noninteractive command would
touch. Host aliases and checkout paths are validated so strictly that no
profile can smuggle SSH options, connection details or shell text into the
transport.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WORKERS_SCHEMA_VERSION = 1
MAX_POLICY_BYTES = 64 * 1024
MAX_PROFILES = 16
TRANSPORTS = ("local", "ssh")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# A declared path is injection-proof *by construction*: absolute POSIX,
# each segment limited to letters/digits/dot/underscore/hyphen, and never
# exactly "." or ".." (traversal). No spaces or shell metacharacters can
# appear, so the path cannot open, quote, pipe, comment or escape any fixed
# command template it is interpolated into. Dot-leading *directories* stay
# allowed; only the two traversal segments are refused.
_PATH_CHARS_RE = re.compile(r"^(?:/[A-Za-z0-9._-]{1,255}){1,64}$")


def declared_path_is_safe(path: str) -> bool:
    if not _PATH_CHARS_RE.fullmatch(path):
        return False
    return not any(segment in (".", "..") for segment in path.split("/")[1:])


# An SSH *alias*, never connection details: no "@", ":", "/", spaces or
# option syntax can appear in a string matching this.
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROFILE_KEYS_LOCAL = {"name", "transport", "path"}
_PROFILE_KEYS_SSH = {"name", "transport", "path", "host"}


class WorkersPolicyError(ValueError):
    """The workers profile list is missing, malformed or unsafe; nothing ran."""


@dataclass(frozen=True, slots=True)
class WorkerProfile:
    name: str
    transport: str
    path: str
    host: str | None

    @property
    def is_ssh(self) -> bool:
        return self.transport == "ssh"


@dataclass(frozen=True, slots=True)
class WorkersPolicy:
    profiles: tuple[WorkerProfile, ...]

    def by_name(self, name: str) -> WorkerProfile | None:
        return next((p for p in self.profiles if p.name == name), None)


def _profile(raw: Any, index: int) -> WorkerProfile:
    where = f"profiles[{index}]"
    if not isinstance(raw, dict):
        raise WorkersPolicyError(f"{where} must be a table")
    transport = raw.get("transport")
    if transport not in TRANSPORTS:
        raise WorkersPolicyError(f"{where}.transport must be one of: {', '.join(TRANSPORTS)}")
    unknown = sorted(set(raw) - (_PROFILE_KEYS_SSH if transport == "ssh" else _PROFILE_KEYS_LOCAL))
    if unknown:
        raise WorkersPolicyError(f"{where} has unknown keys: {', '.join(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise WorkersPolicyError(f"{where}.name must be a bounded lower-case identifier")
    path = raw.get("path")
    if not isinstance(path, str) or not declared_path_is_safe(path):
        raise WorkersPolicyError(
            f"{where}.path must be an absolute POSIX path of [A-Za-z0-9._-] "
            "segments without spaces, shell metacharacters or '.'/'..' traversal"
        )
    host = None
    if transport == "ssh":
        host = raw.get("host")
        if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
            raise WorkersPolicyError(
                f"{where}.host must be an explicit SSH alias: [A-Za-z0-9._-] only, "
                "no user@host, port, path or option syntax"
            )
    return WorkerProfile(name=name, transport=transport, path=path, host=host)


def parse_policy(payload: dict[str, Any]) -> WorkersPolicy:
    """Validate the ``devxkit.workers`` table (or a top-level equivalent)."""
    table = payload.get("devxkit", {}).get("workers") if isinstance(payload, dict) else None
    if table is None and isinstance(payload, dict) and "profiles" in payload:
        table = payload
    if not isinstance(table, dict):
        raise WorkersPolicyError("workers profiles missing: declare [devxkit.workers] explicitly")
    if table.get("schema_version") != WORKERS_SCHEMA_VERSION:
        raise WorkersPolicyError(f"workers schema_version must be {WORKERS_SCHEMA_VERSION}")
    unknown = sorted(set(table) - {"schema_version", "profiles"})
    if unknown:
        raise WorkersPolicyError(f"unknown workers keys: {', '.join(unknown)}")
    raw_profiles = table.get("profiles")
    if not isinstance(raw_profiles, list) or not raw_profiles:
        raise WorkersPolicyError("profiles must declare at least one worker profile")
    if len(raw_profiles) > MAX_PROFILES:
        raise WorkersPolicyError(f"at most {MAX_PROFILES} worker profiles")
    profiles = tuple(_profile(raw, index) for index, raw in enumerate(raw_profiles))
    names = [p.name for p in profiles]
    if len(set(names)) != len(names):
        raise WorkersPolicyError("duplicate worker profile name")
    return WorkersPolicy(profiles=profiles)


def load_policy(path: Path) -> WorkersPolicy:
    """Read a bounded regular TOML file; refuse anything else."""
    try:
        info = path.lstat()
    except OSError as error:
        raise WorkersPolicyError(
            f"cannot read workers profiles: {error.strerror or type(error).__name__}"
        ) from None
    if not path.is_file() or path.is_symlink():
        raise WorkersPolicyError("workers profiles must be a regular file, not a symlink")
    if info.st_size > MAX_POLICY_BYTES:
        raise WorkersPolicyError(f"workers profiles exceed {MAX_POLICY_BYTES} bytes")
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise WorkersPolicyError(f"invalid workers profiles TOML: {type(error).__name__}") from None
    return parse_policy(payload)
