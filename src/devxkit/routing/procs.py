"""Process identity evidence over ``ProcFS`` (read-only; never signals anything).

A process is identified by ``pid`` + ``starttime`` (+ boot id), never by pid
alone. Four outcomes are kept apart because they mean different things for
ownership: *missing* (no such process), *reused* (the pid now belongs to a
different process), *zombie* (exited, not yet reaped) and *unreadable* (the
table or entry cannot be read, so absence is **not** proven).
"""

from __future__ import annotations

import os
from typing import Any

from devxkit.agent.observability import ProcFS, classify, discover

PROVIDER_OF_AGENT = {
    "codex": "codex",
    "claude": "claude",
    "opencode": "opencode",
    "cursor-agent": "cursor",
}
_MAX_LINEAGE = 64


def boot_id(procfs: ProcFS) -> str | None:
    try:
        text = (procfs.root / "sys" / "kernel" / "random" / "boot_id").read_text().strip()
    except OSError:
        return None
    return text or None


def _norm(path: str | None) -> str | None:
    if path is None:
        return None
    return os.path.normpath(path.removesuffix(" (deleted)"))


def observe(procfs: ProcFS, pid: int) -> dict[str, Any]:
    """Return what the process table proves about ``pid`` right now."""
    if not procfs.available():
        return {"status": "unreadable", "detail": "process table not readable"}
    entry = procfs.root / str(pid)
    try:
        entry.stat()
    except FileNotFoundError:
        return {"status": "missing"}
    except OSError:
        return {"status": "unreadable", "detail": "process entry not accessible"}
    fields = procfs.stat_fields(pid)
    if fields is None:
        try:
            entry.stat()
        except FileNotFoundError:
            return {"status": "missing"}
        except OSError:
            pass
        return {"status": "unreadable", "detail": "process stat not readable"}
    state, starttime = fields
    result: dict[str, Any] = {"status": "present", "state": state, "starttime": starttime}
    if state in ("Z", "X"):
        result["status"] = "zombie"
        return result
    result["owned"] = procfs.owned(pid)
    exe = procfs.link(pid, "exe")
    agent, _mode = classify(exe, procfs.argv_head(pid))
    result["provider"] = PROVIDER_OF_AGENT.get(agent) if agent else None
    result["exe_readable"] = exe is not None
    result["cwd"] = _norm(procfs.link(pid, "cwd"))
    return result


def verify_recorded(procfs: ProcFS, recorded: dict[str, Any], worktree: str) -> dict[str, Any]:
    """Judge the recorded owner process: ``present`` blocks, ``gone`` allows, else unknown."""
    pid = recorded["pid"]
    now_boot = boot_id(procfs)
    if recorded.get("boot_id") and now_boot and recorded["boot_id"] != now_boot:
        return {"verdict": "gone", "kind": "boot_changed", "pid": pid}
    seen = observe(procfs, pid)
    status = seen["status"]
    if status == "unreadable":
        return {"verdict": "unknown", "kind": "unreadable", "pid": pid, "detail": seen["detail"]}
    if status == "missing":
        return {"verdict": "gone", "kind": "missing", "pid": pid}
    if seen["starttime"] != recorded["starttime"]:
        return {
            "verdict": "gone",
            "kind": "reused",
            "pid": pid,
            "recorded_starttime": recorded["starttime"],
            "observed_starttime": seen["starttime"],
        }
    if status == "zombie":
        return {"verdict": "gone", "kind": "zombie", "pid": pid}
    cwd_matches = seen.get("cwd") == _norm(worktree)
    provider_matches = seen.get("provider") == recorded["provider"]
    return {
        "verdict": "present",
        "kind": "match" if cwd_matches and provider_matches else "divergent",
        "pid": pid,
        "cwd_matches": cwd_matches,
        "provider_matches": provider_matches,
    }


def verify_claimant(
    procfs: ProcFS, pid: int, worktree: str, provider: str
) -> tuple[dict[str, Any] | None, list[str]]:
    """Return the exact identity of a live process or the reasons it cannot be trusted."""
    seen = observe(procfs, pid)
    if seen["status"] != "present":
        return None, [f"process_{seen['status']}"]
    reasons: list[str] = []
    if not seen.get("owned"):
        # Another user's process is a provable fact, not evidence about this worker.
        reasons.append("process_not_owned")
    if not seen.get("exe_readable") or seen.get("provider") is None:
        reasons.append("provider_identity_unverified")
    elif seen["provider"] != provider:
        reasons.append("provider_mismatch")
    if seen.get("cwd") != _norm(worktree):
        reasons.append("cwd_mismatch")
    if reasons:
        return None, reasons
    return {
        "pid": pid,
        "starttime": seen["starttime"],
        "boot_id": boot_id(procfs),
        "cwd": seen["cwd"],
        "provider": seen["provider"],
    }, []


def _ppid(procfs: ProcFS, pid: int) -> int | None:
    try:
        raw = (procfs.root / str(pid) / "stat").read_text(errors="replace")
    except OSError:
        return None
    rest = raw[raw.rfind(")") + 2 :].split()
    return int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else None


def _descends_from(procfs: ProcFS, pid: int, ancestor: int) -> bool:
    current: int | None = pid
    for _ in range(_MAX_LINEAGE):
        if current is None or current <= 1:
            return False
        if current == ancestor:
            return True
        current = _ppid(procfs, current)
    return False


def agent_processes_in(
    procfs: ProcFS, worktree: str, *, exempt_pid: int | None = None
) -> list[dict[str, Any]]:
    """Agent processes of this user whose cwd is the worktree, minus ``exempt_pid`` lineage."""
    root = _norm(worktree) or worktree
    found: list[dict[str, Any]] = []
    for proc in discover(procfs):
        cwd = _norm(proc.cwd)
        if cwd is None or not (cwd == root or cwd.startswith(root + os.sep)):
            continue
        if exempt_pid is not None and _descends_from(procfs, proc.pid, exempt_pid):
            continue
        found.append(
            {
                "pid": proc.pid,
                "starttime": proc.starttime,
                "provider": PROVIDER_OF_AGENT.get(proc.agent),
                "cwd": cwd,
            }
        )
    return found
