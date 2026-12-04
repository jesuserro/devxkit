"""Private process and clock evidence for the existing local CI runner."""

from __future__ import annotations

import hashlib
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _boot_scope() -> tuple[str, int, int]:
    return (
        Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        Path("/proc/self/ns/pid").stat().st_ino,
        Path("/proc/self/ns/time").stat().st_ino,
    )


def process_identity(pid: int) -> dict | None:
    try:
        boot, namespace, clock = _boot_scope()
        proc = Path("/proc") / str(pid)
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in ("Z", "X") or (proc / "ns/pid").stat().st_ino != namespace:
            return None
        return {
            "pid": pid,
            "boot": boot,
            "namespace": namespace,
            "clock": clock,
            "start_ticks": int(fields[19]),
        }
    except (OSError, ValueError, IndexError):
        return None


def process_state(identity: object) -> str:
    """Distinguish a verified process from an exited/replaced or unverifiable one."""
    if not isinstance(identity, dict) or set(identity) != {
        "pid",
        "boot",
        "namespace",
        "clock",
        "start_ticks",
    }:
        return "unknown"
    pid = identity["pid"]
    if (
        type(pid) is not int
        or not 0 < pid < 2**31
        or type(identity["namespace"]) is not int
        or type(identity["clock"]) is not int
        or type(identity["start_ticks"]) is not int
        or not isinstance(identity["boot"], str)
    ):
        return "unknown"
    try:
        boot, namespace, clock = _boot_scope()
    except (OSError, ValueError):
        return "unknown"
    if namespace != identity["namespace"] or clock != identity["clock"]:
        return "unknown"
    if boot != identity["boot"]:
        return "stale"
    try:
        proc = Path("/proc") / str(pid)
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if int(fields[19]) != identity["start_ticks"] or fields[0] in ("Z", "X"):
            return "stale"
        return "live" if (proc / "ns/pid").stat().st_ino == namespace else "unknown"
    except (FileNotFoundError, ProcessLookupError):
        return "stale"
    except (OSError, ValueError, IndexError):
        return "unknown"


def elapsed(started: object) -> float | None:
    now = monotonic_ns()
    if type(started) is int and 0 < started <= now:
        return round((now - started) / 1e9, 3)
    return None


def runtime_scope(root: Path) -> str | None:
    """Fingerprint the host, runner runtime and tracked dependency inputs."""
    try:
        host = Path("/etc/machine-id").read_text().strip()
        if not host:
            return None
        digest = hashlib.sha256()
        for source in (Path(__file__), Path(__file__).with_name("runner.py")):
            digest.update(hashlib.sha256(source.read_bytes()).digest())
        for value in (host, platform.platform(), sys.version, os.path.realpath(sys.executable)):
            digest.update(value.encode() + b"\0")
        for name in (
            "uv.lock",
            "pyproject.toml",
            "requirements.txt",
            "poetry.lock",
            "package.json",
            "pnpm-lock.yaml",
            "package-lock.json",
            "yarn.lock",
            "Cargo.lock",
            "go.sum",
            "flake.lock",
            ".tool-versions",
            "mise.toml",
        ):
            path = root / name
            if path.is_symlink():
                return None
            if path.is_file():
                with path.open("rb") as handle:
                    data = handle.read((4 << 20) + 1)
                if len(data) > 4 << 20:
                    return None
                digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        return digest.hexdigest()
    except OSError:
        return None
