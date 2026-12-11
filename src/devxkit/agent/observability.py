"""Read-only agent runtime observability: ``devxkit agent status`` / ``devxkit agent tail``.

Ported from Dotfiles v1.0.73 ``scripts/agent_observability.py`` (blob
``b2d6d0919d``) so the behavior travels with DevXKit; the Dotfiles
``agent-status``/``agent-tail`` wrappers can delegate with unchanged argv and
exit codes. Stdlib only. The fd-level ``os`` calls (``O_NOFOLLOW``, ``pread``,
realpath containment) are kept verbatim instead of pathlib on purpose.

Safety contract (see docs/agent-observability.md):
- Never signals, kills, spawns models, runs a daemon or reads stdin/TTY.
- Process discovery reads only the invoking user's /proc entries: stat, exe,
  cwd, fd link targets, and the first argv tokens used for classification.
  Raw argv and environment are never emitted.
- Codex tailing prints only ``response_item``/``message`` records whose role is
  ``assistant`` (``output_text`` parts). Prompts, tools, reasoning and
  credentials are never read into output.
- A PID is followed only with exact evidence: the live process holds the
  rollout file open. Otherwise the tool fails closed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import stat as statmod
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = 1
MAX_PROCS = 20000
MAX_FDS = 1024
MAX_REPO_WALK = 64
MAX_SESSION_FILES = 300
MAX_META_LINE = 256 * 1024
MAX_LINE = 256 * 1024
MAX_OUT_LINE = 2000
TAIL_WINDOW = 8 * 1024 * 1024
POLL_SECONDS = 0.5
FOLLOW_LOG_DEFAULT_TIMEOUT = 120.0
FOLLOW_LOG_MAX_TIMEOUT = 3600.0
DEFAULT_LINES = 20
MAX_LINES = 1000

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_UNRESOLVED = 3
EXIT_TIMEOUT = 4

AGENT_EXES = {
    "codex": "codex",
    "claude": "claude",
    ".claude-wrapped": "claude",
    "cursor-agent": "cursor-agent",
    "opencode": "opencode",
    ".opencode-wrapped": "opencode",
}
INTERPRETERS = {"node", "nodejs", "bun", "deno"}
MODE_TOKENS = {
    "app-server": "app-server",
    "exec": "exec",
    "mcp-server": "mcp-server",
    "resume": "resume",
    "-p": "print",
    "--print": "print",
}
SESSION_ID_RE = re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{7,63}$")
ROLLOUT_RE = re.compile(r"^rollout-.+\.jsonl$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghs_[A-Za-z0-9.\-_]{36,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"
    r"|Bearer\s+[A-Za-z0-9._~+/=-]{16,}|glpat-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}"
    r"|npm_[A-Za-z0-9]{36}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
# Best-effort value redaction for "secret-like key = value" assignments.
ASSIGNMENT_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)"
    r"(\s*[:=]\s*)(['\"]?)[^\s'\"]{8,}"
)


# --------------------------------------------------------------------------
# Process discovery
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Proc:
    agent: str
    pid: int
    starttime: int  # clock ticks since boot (identity with pid)
    state: str  # RUNNING | UNKNOWN
    cwd: str | None
    mode: str | None
    started_at: float | None

    @property
    def identity(self) -> str:
        return f"{self.pid}:{self.starttime}"


class ProcFS:
    """Thin /proc reader; ``root`` is injectable for deterministic fixtures."""

    def __init__(self, root: str = "/proc", uid: int | None = None, clk_tck: int | None = None):
        self.root = Path(root)
        getuid = getattr(os, "getuid", None)
        self.uid = (getuid() if getuid else -1) if uid is None else uid
        self.clk_tck = clk_tck or (os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100)

    def available(self) -> bool:
        """True when a process table is readable (Linux-style /proc)."""
        return self.root.is_dir() and os.access(self.root, os.R_OK | os.X_OK)

    def pids(self) -> Iterator[int]:
        try:
            with os.scandir(self.root) as it:
                for n, entry in enumerate(it):
                    if n >= MAX_PROCS:
                        return
                    if entry.name.isdigit():
                        yield int(entry.name)
        except OSError:
            return

    def owned(self, pid: int) -> bool:
        try:
            return os.stat(self.root / str(pid)).st_uid == self.uid
        except OSError:
            return False

    def stat_fields(self, pid: int) -> tuple[str, int] | None:
        """Return (state, starttime) or None. Parses after the last ')' of comm."""
        try:
            raw = (self.root / str(pid) / "stat").read_text(errors="replace")
        except OSError:
            return None
        end = raw.rfind(")")
        if end < 0:
            return None
        rest = raw[end + 2 :].split()
        # rest[0]=state ... starttime is field 22 overall -> rest[19]
        if len(rest) < 20 or not rest[19].isdigit():
            return None
        return rest[0], int(rest[19])

    def link(self, pid: int, name: str) -> str | None:
        try:
            return os.readlink(self.root / str(pid) / name)
        except OSError:
            return None

    def argv_head(self, pid: int, limit: int = 3) -> list[str]:
        try:
            with open(self.root / str(pid) / "cmdline", "rb") as fh:
                data = fh.read(4096)
        except OSError:
            return []
        return [p.decode("utf-8", "replace") for p in data.split(b"\0")[:limit] if p != b""]

    def fd_targets(self, pid: int) -> list[str]:
        out: list[str] = []
        try:
            with os.scandir(self.root / str(pid) / "fd") as it:
                for n, entry in enumerate(it):
                    if n >= MAX_FDS:
                        break
                    try:
                        out.append(os.readlink(entry.path))
                    except OSError:
                        continue
        except OSError:
            pass
        return out

    def fd_identities(self, pid: int) -> list[tuple[str, int, int]]:
        """(target, st_dev, st_ino) of each open fd, stat'ed through /proc/PID/fd."""
        out: list[tuple[str, int, int]] = []
        try:
            with os.scandir(self.root / str(pid) / "fd") as it:
                for n, entry in enumerate(it):
                    if n >= MAX_FDS:
                        break
                    try:
                        target = os.readlink(entry.path)
                        st = os.stat(entry.path)
                    except OSError:
                        continue
                    out.append((target, st.st_dev, st.st_ino))
        except OSError:
            pass
        return out

    def boot_time(self) -> float | None:
        try:
            for line in (self.root / "stat").read_text(errors="replace").splitlines():
                if line.startswith("btime "):
                    return float(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return None


def _clean_exe(path: str | None) -> str | None:
    if path is None:
        return None
    return path.removesuffix(" (deleted)")


def classify(exe: str | None, argv: list[str]) -> tuple[str | None, str | None]:
    """Classify by the real executable, never by a wrapper's command text.

    Shells, ``timeout``, ``env``, ``nix`` and the like are never agents even if
    their argv mentions one. Interpreter-hosted agents (node scripts) count only
    when the script path itself names the agent.
    """
    exe = _clean_exe(exe)
    if not exe:
        return None, None
    base = os.path.basename(exe)
    agent = AGENT_EXES.get(base)
    mode_idx = 1
    if agent is None and "cursor-agent" in Path(exe).parts:
        agent = "cursor-agent"
    if agent is None and base in INTERPRETERS:
        for token in argv[1:3]:
            if token.startswith("-"):
                continue
            tbase = os.path.basename(token)
            tagent = AGENT_EXES.get(tbase) or (
                "cursor-agent" if "cursor-agent" in Path(token).parts else None
            )
            if tagent:
                agent = tagent
                mode_idx = argv.index(token) + 1
            break
    if agent is None:
        return None, None
    mode = None
    if len(argv) > mode_idx:
        mode = MODE_TOKENS.get(argv[mode_idx])
    return agent, mode


def discover(procfs: ProcFS, now: float | None = None) -> list[Proc]:  # noqa: ARG001
    boot = procfs.boot_time()
    found: list[Proc] = []
    self_pid = os.getpid()
    for pid in procfs.pids():
        if pid == self_pid or not procfs.owned(pid):
            continue
        exe = procfs.link(pid, "exe")
        agent, mode = classify(exe, procfs.argv_head(pid))
        if agent is None:
            continue
        sf = procfs.stat_fields(pid)
        if sf is None:
            # Raced away or unreadable: report only what we can prove.
            continue
        state_char, start = sf
        if state_char in ("Z", "X"):
            continue  # exited; not a running agent
        state = "RUNNING" if state_char in ("R", "S", "D", "I") else "UNKNOWN"
        started = (boot + start / procfs.clk_tck) if boot is not None else None
        found.append(Proc(agent, pid, start, state, procfs.link(pid, "cwd"), mode, started))
    found.sort(key=lambda p: (p.agent, p.pid))
    return found


# --------------------------------------------------------------------------
# Project / worktree resolution
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class RepoInfo:
    root: str
    worktree: bool


def repo_info(cwd: str | None) -> RepoInfo | None:
    """Nearest validated repository root for an existing absolute directory."""
    if not cwd or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        return None
    cur = cwd
    for _ in range(MAX_REPO_WALK):
        git = os.path.join(cur, ".git")
        try:
            st = os.lstat(git)
        except OSError:
            st = None
        if st is not None:
            if statmod.S_ISDIR(st.st_mode) and os.path.isfile(os.path.join(git, "HEAD")):
                return RepoInfo(cur, False)
            if statmod.S_ISREG(st.st_mode):
                try:
                    with open(git, "rb") as fh:
                        head = fh.read(1024).decode("utf-8", "replace")
                except OSError:
                    head = ""
                if head.startswith("gitdir:") and os.path.exists(head[7:].strip().split("\n")[0]):
                    return RepoInfo(cur, True)
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
    return None


def same_project(session_cwd: str | None, want_cwd: str, want_repo: RepoInfo | None) -> bool:
    """Exact cwd match, or both resolve to the same validated repo root."""
    if not session_cwd:
        return False
    if os.path.normpath(session_cwd) == os.path.normpath(want_cwd):
        return True
    if want_repo is None:
        return False
    if os.path.normpath(session_cwd) == os.path.normpath(want_repo.root):
        return True
    info = repo_info(session_cwd)
    return info is not None and info.root == want_repo.root


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    s = int(max(seconds, 0))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d{h:02d}h"
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def build_status(procfs: ProcFS, now: float) -> dict:
    agents = []
    for p in discover(procfs, now):
        info = repo_info(p.cwd)
        agents.append(
            {
                "agent": p.agent,
                "pid": p.pid,
                "starttime_ticks": p.starttime,
                "identity": p.identity,
                "started_at": p.started_at,
                "duration_seconds": None
                if p.started_at is None
                else max(round(now - p.started_at, 1), 0.0),
                "state": p.state,
                "mode": p.mode,
                "cwd": p.cwd,
                "repo_root": info.root if info else None,
                "project": os.path.basename(info.root) if info else None,
                "worktree": info.worktree if info else None,
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now,
        "scope": "current user processes only",
        "process_inspection": "available" if procfs.available() else "unavailable",
        "state_semantics": "RUNNING = process present with this pid+starttime; "
        "UNKNOWN = present but not provably running. "
        "Silence or idleness is never reported as waiting.",
        "provenance": {
            "source": str(procfs.root),
            "identity_method": "pid+starttime_ticks from /proc/PID/stat",
            "classification": "executable basename and interpreter argv; no env/secret inspection",
        },
        "agents": agents,
    }


def cmd_status(args: argparse.Namespace) -> int:
    now = args.now if args.now is not None else time.time()
    procfs = ProcFS(args.proc_root)
    data = build_status(procfs, now)
    unavailable = data["process_inspection"] != "available"
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return EXIT_UNRESOLVED if unavailable else EXIT_OK
    if unavailable:
        print(
            "[agent-status] process inspection unavailable (no readable /proc); "
            "agents cannot be listed on this platform",
            file=sys.stderr,
        )
        if args.diagnose:
            print(
                "Diagnosis: /proc is not readable or does not exist; "
                "this tool supports Linux-style /proc only.",
                file=sys.stderr,
            )
        return EXIT_UNRESOLVED
    if not data["agents"]:
        print("No agent processes found for the current user.")
        if args.diagnose:
            print(
                "Diagnosis: process table is readable but no codex/claude/cursor/opencode "
                "process matched. Agents may be closed, running as another user, or using a "
                "wrapper that hides the executable name."
            )
        return EXIT_OK
    print(f"{'AGENT':<13} {'PID':>7} {'START':>9} {'DURATION':>9} {'STATE':<8} {'PROJECT':<22} CWD")
    for a in data["agents"]:
        print(
            f"{a['agent']:<13} {a['pid']:>7} {a['starttime_ticks']:>9} "
            f"{_fmt_duration(a['duration_seconds']):>9} "
            f"{a['state']:<8} {(a['project'] or '-'):<22} {a['cwd'] or '-'}"
        )
    print(
        "\nIdentity is pid+start ticks. RUNNING does not mean busy or waiting; "
        "no exit codes are inferred."
    )
    unknowns = [a for a in data["agents"] if a["state"] == "UNKNOWN"]
    if unknowns and args.diagnose:
        print(
            f"Diagnosis: {len(unknowns)} process(es) are in UNKNOWN state; "
            "their /proc/PID/stat could not be read as RUNNING. They may be traced, "
            "stopped, or in a kernel state that does not report R/S/D/I."
        )
    return EXIT_OK


# --------------------------------------------------------------------------
# Codex session discovery
# --------------------------------------------------------------------------


@dataclass
class Session:
    path: str
    session_id: str
    cwd: str | None
    mtime_ns: int
    size: int
    timestamp: str | None = None
    dev: int = 0
    ino: int = 0
    live: list[Proc] = field(default_factory=list)


def codex_sessions_root(codex_home: str | None) -> Path:
    home = (
        codex_home
        or os.environ.get("CODEX_HOME")
        or os.path.join(os.path.expanduser("~"), ".codex")
    )
    return Path(home) / "sessions"


def safe_open(root_real: str, path: str) -> int | None:
    """Open a regular, non-symlink file whose real path stays under root."""
    try:
        real = os.path.realpath(path)
        if os.path.commonpath([root_real, real]) != root_real or real != os.path.abspath(path):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, ValueError):
        return None
    try:
        if not statmod.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return fd


def read_first_line(fd: int, limit: int) -> bytes | None:
    data = os.pread(fd, limit + 1, 0)
    nl = data.find(b"\n")
    if nl < 0 or nl > limit:
        return None
    return data[:nl]


def _iter_rollouts(root_real: str) -> Iterator[str]:
    """Newest-first YYYY/MM/DD walk, never following symlinks, bounded count."""

    def subdirs(path: str, width: int) -> list[str]:
        try:
            with os.scandir(path) as it:
                names = [
                    e.name
                    for e in it
                    if len(e.name) == width and e.name.isdigit() and e.is_dir(follow_symlinks=False)
                ]
        except OSError:
            return []
        return sorted(names, reverse=True)

    count = 0
    for y in subdirs(root_real, 4):
        for m in subdirs(os.path.join(root_real, y), 2):
            for d in subdirs(os.path.join(root_real, y, m), 2):
                day = os.path.join(root_real, y, m, d)
                try:
                    with os.scandir(day) as it:
                        names = sorted(
                            (
                                e.name
                                for e in it
                                if ROLLOUT_RE.match(e.name) and e.is_file(follow_symlinks=False)
                            ),
                            reverse=True,
                        )
                except OSError:
                    continue
                for name in names:
                    if count >= MAX_SESSION_FILES:
                        return
                    count += 1
                    yield os.path.join(day, name)


def scan_sessions(sessions_root: Path) -> list[Session]:
    try:
        root_real = os.path.realpath(sessions_root)
    except OSError:
        return []
    if not os.path.isdir(root_real):
        return []
    out: list[Session] = []
    for path in _iter_rollouts(root_real):
        fd = safe_open(root_real, path)
        if fd is None:
            continue
        try:
            st = os.fstat(fd)
            line = read_first_line(fd, MAX_META_LINE)
        except OSError:
            line = None
        finally:
            os.close(fd)
        if line is None:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        payload = obj.get("payload") if isinstance(obj, dict) else None
        if not isinstance(payload, dict) or obj.get("type") != "session_meta":
            continue
        sid = payload.get("id")
        name = os.path.basename(path)
        if (
            not isinstance(sid, str)
            or not SESSION_ID_RE.match(sid)
            or not name.endswith(f"-{sid}.jsonl")
        ):
            continue  # native metadata must agree with the file name
        cwd = payload.get("cwd")
        ts = payload.get("timestamp")
        out.append(
            Session(
                path,
                sid,
                cwd if isinstance(cwd, str) else None,
                st.st_mtime_ns,
                st.st_size,
                ts if isinstance(ts, str) else None,
                st.st_dev,
                st.st_ino,
            )
        )
    return out


def attach_live(sessions: list[Session], procfs: ProcFS, root_real: str) -> None:  # noqa: ARG001
    """Bind sessions to live Codex processes holding the exact rollout fd open."""
    by_path = {s.path: s for s in sessions}
    for p in discover(procfs):
        if p.agent != "codex":
            continue
        for target, dev, ino in procfs.fd_identities(p.pid):
            s = by_path.get(_clean_exe(target) or "")
            # Path alone is not proof: the open fd must be the very same inode/dev.
            if s is not None and (dev, ino) == (s.dev, s.ino) and p not in s.live:
                # Re-verify identity so a recycled PID is not bound to stale evidence.
                sf = procfs.stat_fields(p.pid)
                if sf is not None and sf[1] == p.starttime:
                    s.live.append(p)


# --------------------------------------------------------------------------
# Tail
# --------------------------------------------------------------------------


def sanitize(text: str) -> str:
    text = ANSI_RE.sub("", text)
    text = "".join(c if (c.isprintable() or c == "\t") else " " for c in text)
    text = SECRET_RE.sub("[REDACTED]", text)
    text = ASSIGNMENT_SECRET_RE.sub(r"\1\2\3[REDACTED]", text)
    if len(text) > MAX_OUT_LINE:
        text = text[:MAX_OUT_LINE] + "…"
    return text


def assistant_lines(raw_line: bytes) -> tuple[list[str], str | None]:
    """Return (visible assistant lines, explicit event marker). Strictly allowlisted."""
    if len(raw_line) > MAX_LINE:
        return [], None
    try:
        obj = json.loads(raw_line)
    except ValueError:
        return [], None
    if not isinstance(obj, dict):
        return [], None
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return [], None
    kind = obj.get("type")
    if kind == "event_msg":
        ptype = payload.get("type")
        if ptype in ("task_started", "task_complete"):
            return [], ptype
        return [], None
    if (
        kind != "response_item"
        or payload.get("type") != "message"
        or payload.get("role") != "assistant"
    ):
        return [], None
    lines: list[str] = []
    content = payload.get("content")
    if isinstance(content, list):
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            ):
                lines.extend(sanitize(line) for line in part["text"].splitlines() if line.strip())
    return lines, None


def read_history(fd: int, size: int, n: int) -> tuple[list[str], list[str], int]:
    """Last ``n`` assistant lines from a bounded trailing window; returns end offset."""
    start = max(size - TAIL_WINDOW, 0)
    data = os.pread(fd, size - start, start)
    # Complete lines only: drop an unterminated trailing fragment and, if the
    # window began mid-file, the first (possibly cut) line.
    last_nl = data.rfind(b"\n")
    complete_end = start + last_nl + 1 if last_nl >= 0 else start
    chunk = data[: last_nl + 1] if last_nl >= 0 else b""
    parts = chunk.split(b"\n")[:-1]
    if start > 0 and parts:
        parts = parts[1:]
    out: list[str] = []
    events: list[str] = []
    for raw in parts:
        lines, ev = assistant_lines(raw)
        out.extend(lines)
        if ev:
            events.append(ev)
    return out[-n:], events, complete_end


def note(msg: str) -> None:
    print(f"[agent-tail] {msg}", file=sys.stderr, flush=True)


def _emit(lines: list[str]) -> bool:
    try:
        for line in lines:
            print(line, flush=True)
        return True
    except BrokenPipeError:
        return False


def candidate_summary(cands: list[Session]) -> str:
    return "; ".join(
        f"{s.session_id[:8]}" + (f" pid:{','.join(p.identity for p in s.live)}" if s.live else "")
        for s in cands[:8]
    )


def resolve(args: argparse.Namespace, sessions: list[Session], procfs: ProcFS) -> Session | None:
    """Pick exactly one session or explain on stderr; None means unresolved."""
    cwd = os.path.realpath(args.cwd or os.getcwd())
    want = repo_info(cwd)
    if args.session:
        sid = args.session
        exact = [s for s in sessions if s.session_id == sid]
        cands = exact or ([s for s in sessions if len(sid) >= 8 and s.session_id.startswith(sid)])
        if len(cands) == 1:
            return cands[0]
        note(
            "session id not found in scanned sessions"
            if not cands
            else f"ambiguous session id: {candidate_summary(cands)}"
        )
        return None
    if args.pid is not None:
        procs = [
            p
            for p in discover(procfs)
            if p.pid == args.pid
            and p.agent == "codex"
            and (args.start_ticks is None or p.starttime == args.start_ticks)
        ]
        if not procs:
            identity = (
                f"{args.pid}:{args.start_ticks}"
                if args.start_ticks is not None
                else f"pid {args.pid}"
            )
            note(
                f"{identity} is not a live Codex process of this user "
                "(it may have exited or been reused)"
            )
            return None
        # Bind against the very process just verified (pid AND start ticks), never a bare PID.
        target = procs[0].identity
        bound = [s for s in sessions if any(p.identity == target for p in s.live)]
        if len(bound) == 1:
            return bound[0]
        if not bound:
            note(
                f"cannot prove which session pid {args.pid} writes (no open rollout file); "
                "refusing to guess. "
                "Use --latest or --session ID for historical output."
            )
        else:
            note(
                f"pid {args.pid} holds several sessions open (ambiguous): "
                f"{candidate_summary(bound)}"
            )
        return None
    scoped = [s for s in sessions if same_project(s.cwd, cwd, want)]
    if args.latest:
        if not scoped:
            note("no Codex session found for this project/worktree")
            return None
        scoped.sort(key=lambda s: (s.mtime_ns, s.path), reverse=True)
        if len(scoped) > 1 and scoped[0].mtime_ns == scoped[1].mtime_ns:
            note(f"ambiguous latest (identical timestamps): {candidate_summary(scoped[:2])}")
            return None
        return scoped[0]
    live = [s for s in scoped if s.live]
    if len(live) == 1:
        return live[0]
    if not live:
        note(
            "no live Codex session bound to this project (exact open-file evidence required; "
            "Codex may append and close the file). "
            "Try: devxkit agent tail codex --latest --follow-log"
        )
    else:
        note(
            "multiple active sessions in this project, pick one with --session ID: "
            f"{candidate_summary(live)}"
        )
    return None


# --------------------------------------------------------------------------
# Claude Code historical tail (exact cwd, current user, visible text only)
# --------------------------------------------------------------------------

CLAUDE_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CLAUDE_HEAD_BYTES = 256 * 1024


def claude_projects_dir(claude_home: str | None, cwd: str) -> Path:
    home = (
        claude_home
        or os.environ.get("CLAUDE_CONFIG_DIR")
        or os.path.join(os.path.expanduser("~"), ".claude")
    )
    return Path(home) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)


def claude_assistant_lines(raw_line: bytes, sid: str, cwd: str) -> list[str]:
    """Visible ``text`` parts of main-thread assistant records of this exact session/cwd."""
    if len(raw_line) > MAX_LINE:
        return []
    try:
        obj = json.loads(raw_line)
    except ValueError:
        return []
    if not isinstance(obj, dict) or obj.get("type") != "assistant":
        return []
    if obj.get("isSidechain") is not False:
        return []
    if obj.get("cwd") != cwd or obj.get("sessionId") != sid:
        return []
    msg = obj.get("message")
    if (
        not isinstance(msg, dict)
        or msg.get("role") != "assistant"
        or msg.get("model") == "<synthetic>"
    ):
        return []
    out: list[str] = []
    content = msg.get("content")
    if isinstance(content, list):
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ):
                out.extend(sanitize(line) for line in part["text"].splitlines() if line.strip())
    return out


def _claude_verified(fd: int, sid: str, cwd: str) -> bool:
    """Native evidence: first record carrying cwd+sessionId matches exactly."""
    head = os.pread(fd, CLAUDE_HEAD_BYTES, 0)
    for raw in head.split(b"\n")[:200]:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and "cwd" in obj and "sessionId" in obj:
            return obj["sessionId"] == sid and obj["cwd"] == cwd
    return False


def cmd_tail_claude(args: argparse.Namespace) -> int:
    if args.pid is not None:
        note("claude supports historical output and explicit-session --follow-log only: no --pid")
        return EXIT_USAGE
    if bool(args.latest) == bool(args.session):
        note("claude requires exactly one of --latest or --session ID (exact UUID)")
        return EXIT_USAGE
    if args.follow_log:
        if not args.session:
            note("claude --follow-log requires --session FULL_UUID (not --latest or default)")
            return EXIT_USAGE
        if args.no_follow:
            note("--follow-log conflicts with --no-follow")
            return EXIT_USAGE
        if args.timeout is None:
            args.timeout = FOLLOW_LOG_DEFAULT_TIMEOUT
        if not 0 < args.timeout <= FOLLOW_LOG_MAX_TIMEOUT:
            note(f"--timeout must be >0 and <= {FOLLOW_LOG_MAX_TIMEOUT:g} with --follow-log")
            return EXIT_USAGE
    if args.session and not CLAUDE_UUID_RE.match(args.session):
        note("--session must be a full Claude session UUID")
        return EXIT_USAGE
    if not 1 <= args.lines <= MAX_LINES:
        note(f"--lines must be 1..{MAX_LINES}")
        return EXIT_USAGE
    cwd = os.path.realpath(args.cwd or os.getcwd())
    pdir = claude_projects_dir(args.claude_home, cwd)
    try:
        root_real = os.path.realpath(pdir)
        if os.path.islink(pdir) or not os.path.isdir(root_real):
            raise OSError
        names = []
        if args.session:
            # Explicit session: direct path, no directory enumeration.
            names = [f"{args.session}.jsonl"]
        else:
            with os.scandir(root_real) as it:
                for e in it:
                    if not (
                        e.name.endswith(".jsonl")
                        and CLAUDE_UUID_RE.match(e.name[:-6])
                        and e.is_file(follow_symlinks=False)
                    ):
                        continue
                    if len(names) >= MAX_SESSION_FILES:
                        note(
                            "too many Claude sessions in this project (bounded scan); "
                            "use --session UUID"
                        )
                        return EXIT_UNRESOLVED
                    names.append(e.name)
    except OSError:
        note("no Claude project directory for this exact cwd")
        return EXIT_UNRESOLVED
    cands: list[tuple[int, str, int]] = []
    for name in names:
        path = os.path.join(root_real, name)
        fd = safe_open(root_real, path)
        if fd is None:
            continue
        try:
            st = os.fstat(fd)
            if st.st_uid == os.getuid() and _claude_verified(fd, name[:-6], cwd):
                cands.append((st.st_mtime_ns, name, st.st_size))
        except OSError:
            pass
        finally:
            os.close(fd)
    if not cands:
        note("no verified Claude session for this exact cwd (fail closed)")
        return EXIT_UNRESOLVED
    cands.sort(reverse=True)
    if args.latest and len(cands) > 1 and cands[0][0] == cands[1][0]:
        note("ambiguous latest (identical timestamps)")
        return EXIT_UNRESOLVED
    _, name, _ = cands[0]
    fd = safe_open(root_real, os.path.join(root_real, name))
    if fd is None:
        note("session file is not a safe regular file")
        return EXIT_UNRESOLVED
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or not _claude_verified(fd, name[:-6], cwd):
            note("session file changed or failed re-verification (fail closed)")
            return EXIT_UNRESOLVED
        size = st.st_size
        start = max(size - TAIL_WINDOW, 0)
        data = os.pread(fd, size - start, start)
        last_nl = data.rfind(b"\n")
        parts = data[: last_nl + 1].split(b"\n")[:-1] if last_nl >= 0 else []
        # Follow resumes after the last complete line; a partial tail is re-read later.
        offset = start + last_nl + 1 if last_nl >= 0 else start
        if start > 0 and parts:
            parts = parts[1:]
        sid = name[:-6]
        out: list[str] = []
        for raw in parts:
            out.extend(claude_assistant_lines(raw, sid, cwd))
        label = (
            "log-file follow only, no process identity claimed"
            if args.follow_log
            else "historical (claude)"
        )
        note(f"session {name[:8]} project={os.path.basename(cwd) or '?'} {label}")
        if not _emit(out[-args.lines :]) or not args.follow_log:
            return EXIT_OK
        sel = Session(
            path=os.path.join(root_real, name),
            session_id=sid,
            cwd=cwd,
            mtime_ns=st.st_mtime_ns,
            size=size,
        )
        return follow(
            fd,
            sel,
            None,
            st.st_ino,
            offset,
            ProcFS(),
            args,
            parse=lambda raw: (claude_assistant_lines(raw, sid, cwd), None),
        )
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


# --------------------------------------------------------------------------
# OpenCode historical tail (SQLite read-only, exact directory, text parts only)
# --------------------------------------------------------------------------

OPENCODE_ID_RE = re.compile(r"^ses_[A-Za-z0-9]{10,64}$")
OPENCODE_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_./:-]{1,64}$")
OPENCODE_MAX_DB = 16 * 1024**3
OPENCODE_MAX_ROWS = 2000
OPENCODE_MAX_SECONDS = 5.0
OPENCODE_WATCH_DEFAULT = 2.0
OPENCODE_WATCH_MIN = 0.5
OPENCODE_WATCH_MAX = 60.0


@dataclass(frozen=True)
class OpenCodeTailResult:
    """Structured OpenCode historical read (no private payloads)."""

    status: str  # ok | empty_text | missing_session | unsupported_schema | ambiguous | db_error
    session_id: str | None = None
    schema: str | None = None  # v2 | legacy
    lines: tuple[str, ...] = ()
    activity: tuple[tuple[str, int], ...] = ()  # (tool_name, count)


def _opencode_line_delta(previous: list[str], current: list[str]) -> list[str]:
    """Emit new lines via bounded suffix/prefix overlap against the prior snapshot.

    Identical repeated lines are preserved when they extend the previous window.
    No overlap falls back to emitting the full current snapshot (explicit replace).
    """
    if not current:
        return []
    if not previous:
        return list(current)
    if previous == current:
        return []
    max_k = min(len(previous), len(current))
    for k in range(max_k, 0, -1):
        if previous[-k:] == current[:k]:
            return list(current[k:])
    return list(current)


def opencode_db_path(db: str | None) -> str:
    if db:
        return db
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(base, "opencode", "opencode.db")


def _opencode_table_names(con) -> set[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {r[0] for r in rows if isinstance(r[0], str)}


def _opencode_schema_kind(tables: set[str]) -> str | None:
    """Return 'v2', 'legacy', 'both', or None when neither supported shape is present."""
    has_v2 = {"session_v2", "session_message"} <= tables
    has_legacy = {"session", "message", "part"} <= tables
    if has_v2 and has_legacy:
        return "both"
    if has_v2:
        return "v2"
    if has_legacy:
        return "legacy"
    return None


def _opencode_safe_tool_name(name: object) -> str | None:
    if isinstance(name, str) and OPENCODE_TOOL_NAME_RE.match(name):
        return name
    return None


def _opencode_collect_text_lines(texts: Iterator[str], n: int) -> list[str]:
    """Accumulate newest-first text into at most ``n`` sanitized non-empty lines."""
    newest: list[str] = []
    total = 0
    for text in texts:
        if not isinstance(text, str):
            continue
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_LINE:
            continue
        total += len(encoded)
        if total > TAIL_WINDOW:
            break
        for line in reversed(text.splitlines()):
            if line.strip():
                newest.append(sanitize(line))
                if len(newest) >= n:
                    return list(reversed(newest))
    return list(reversed(newest))


def _opencode_activity_from_names(names: list[str]) -> tuple[tuple[str, int], ...]:
    counts: dict[str, int] = {}
    order: list[str] = []
    for name in names:
        safe = _opencode_safe_tool_name(name)
        if safe is None:
            continue
        if safe not in counts:
            order.append(safe)
            counts[safe] = 0
        counts[safe] += 1
    return tuple((name, counts[name]) for name in order)


def _opencode_parse_v2_message_data(
    data: object, *, want_text: bool, want_activity: bool
) -> tuple[list[str], list[str]]:
    """Extract assistant-visible text and tool names from one message JSON.

    Never returns reasoning text, tool arguments, results, or other private fields.
    """
    texts: list[str] = []
    tools: list[str] = []
    if not isinstance(data, str):
        return texts, tools
    try:
        payload = json.loads(data)
    except (TypeError, ValueError, json.JSONDecodeError):
        return texts, tools
    if not isinstance(payload, dict):
        return texts, tools
    content = payload.get("content")
    if isinstance(content, str):
        if want_text and content.strip():
            texts.append(content)
        return texts, tools
    if not isinstance(content, list):
        return texts, tools
    for part in content:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if want_text and ptype == "text":
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text)
        elif want_activity and ptype == "tool":
            # Only the tool name; ignore state/input/content/output entirely.
            name = _opencode_safe_tool_name(part.get("name"))
            if name is not None:
                tools.append(name)
    return texts, tools


def _opencode_parse_v2_part_row(
    part_type: object, data: object, *, want_text: bool, want_activity: bool
) -> tuple[list[str], list[str]]:
    """Parse a ``session_part`` row; type column is authoritative when present."""
    texts: list[str] = []
    tools: list[str] = []
    ptype = part_type if isinstance(part_type, str) else None
    payload: object = None
    if isinstance(data, str):
        with contextlib.suppress(TypeError, ValueError, json.JSONDecodeError):
            payload = json.loads(data)
    if ptype is None and isinstance(payload, dict):
        raw = payload.get("type")
        ptype = raw if isinstance(raw, str) else None
    if want_text and ptype == "text":
        text = None
        if isinstance(payload, dict):
            text = payload.get("text")
        if isinstance(text, str) and text.strip():
            texts.append(text)
    elif want_activity and ptype == "tool":
        name = None
        if isinstance(payload, dict):
            name = payload.get("name") or payload.get("tool")
        safe = _opencode_safe_tool_name(name)
        if safe is not None:
            tools.append(safe)
    return texts, tools


def _opencode_select_session(
    con, table: str, cwd: str, sid: str | None
) -> tuple[str | None, str | None]:
    """Return (session_id, error_status) for an exact-cwd top-level session."""
    if sid:
        rows = con.execute(
            f"SELECT id FROM {table} WHERE id=? AND directory=? AND parent_id IS NULL LIMIT 2",
            (sid, cwd),
        ).fetchall()
    else:
        rows = con.execute(
            f"SELECT id, time_updated FROM {table} WHERE directory=? AND parent_id IS NULL "
            "ORDER BY time_updated DESC, id DESC LIMIT 2",
            (cwd,),
        ).fetchall()
        if len(rows) == 2 and rows[0][1] == rows[1][1]:
            return None, "ambiguous"
    if not rows or (sid and len(rows) != 1) or not isinstance(rows[0][0], str):
        return None, "missing_session"
    found = rows[0][0]
    if not OPENCODE_ID_RE.match(found):
        return None, "missing_session"
    return found, None


def _opencode_read_legacy(
    con, sid: str, n: int, *, want_activity: bool
) -> tuple[list[str], tuple[tuple[str, int], ...]]:
    parts = con.execute(
        "SELECT json_extract(p.data,'$.text'), json_extract(p.data,'$.type'), "
        "json_extract(p.data,'$.name'), json_extract(p.data,'$.tool') FROM part p "
        "JOIN message m ON m.id=p.message_id AND m.session_id=p.session_id "
        "WHERE p.session_id=? AND json_extract(m.data,'$.role')='assistant' "
        "ORDER BY p.time_created DESC, p.id DESC LIMIT ?",
        (sid, OPENCODE_MAX_ROWS),
    )
    text_iter_bits: list[str] = []
    tool_names: list[str] = []
    for text, ptype, name, tool in parts:
        if ptype == "text" and isinstance(text, str):
            text_iter_bits.append(text)
        elif want_activity and ptype == "tool":
            safe = _opencode_safe_tool_name(name) or _opencode_safe_tool_name(tool)
            if safe is not None:
                tool_names.append(safe)
    lines = _opencode_collect_text_lines(iter(text_iter_bits), n)
    return lines, _opencode_activity_from_names(tool_names) if want_activity else ()


def _opencode_read_v2(
    con, tables: set[str], sid: str, n: int, *, want_activity: bool
) -> tuple[list[str], tuple[tuple[str, int], ...]]:
    text_bits: list[str] = []
    tool_names: list[str] = []
    # Current OpenCode Go stores assistant content on session_message.data.
    # When session_part rows exist for the session, prefer that normalized table
    # to avoid double-counting if both are populated.
    use_parts = False
    if "session_part" in tables:
        part_count = con.execute(
            "SELECT 1 FROM session_part WHERE session_id=? LIMIT 1", (sid,)
        ).fetchone()
        use_parts = part_count is not None
    if use_parts:
        part_rows = con.execute(
            "SELECT p.type, p.data FROM session_part p "
            "JOIN session_message m ON m.id=p.message_id AND m.session_id=p.session_id "
            "WHERE p.session_id=? AND m.type='assistant' "
            "ORDER BY m.seq DESC, p.ordinal DESC LIMIT ?",
            (sid, OPENCODE_MAX_ROWS),
        )
        for ptype, data in part_rows:
            texts, tools = _opencode_parse_v2_part_row(
                ptype, data, want_text=True, want_activity=want_activity
            )
            text_bits.extend(texts)
            tool_names.extend(tools)
    else:
        rows = con.execute(
            "SELECT data FROM session_message WHERE session_id=? AND type='assistant' "
            "ORDER BY seq DESC, time_created DESC, id DESC LIMIT ?",
            (sid, OPENCODE_MAX_ROWS),
        )
        for (data,) in rows:
            texts, tools = _opencode_parse_v2_message_data(
                data, want_text=True, want_activity=want_activity
            )
            text_bits.extend(texts)
            tool_names.extend(tools)
    lines = _opencode_collect_text_lines(iter(text_bits), n)
    return lines, _opencode_activity_from_names(tool_names) if want_activity else ()


def opencode_query(
    db: str,
    cwd: str,
    sid: str | None,
    n: int,
    *,
    want_activity: bool = False,
) -> OpenCodeTailResult:
    """Read-only, bounded, exact-directory OpenCode historical query.

    Prefers native ``session_v2`` / ``session_message`` / ``session_part`` when
    present; preserves the legacy ``session`` / ``message`` / ``part`` reader.
    Distinguishes unsupported schema, missing session, ambiguous latest, empty
    visible text, DB/shape read errors, and successful text reads. Activity
    reports tool names/counts only — never arguments, results, or reasoning.
    """
    import sqlite3
    from urllib.parse import quote

    try:
        st = os.lstat(db)
    except OSError:
        return OpenCodeTailResult(status="db_error")
    if not statmod.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > OPENCODE_MAX_DB:
        return OpenCodeTailResult(status="missing_session")
    try:
        con = sqlite3.connect(f"file:{quote(os.path.abspath(db))}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return OpenCodeTailResult(status="db_error")
    try:
        con.execute("PRAGMA query_only=ON")
        deadline = time.monotonic() + OPENCODE_MAX_SECONDS
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        try:
            tables = _opencode_table_names(con)
            kind = _opencode_schema_kind(tables)
        except sqlite3.Error:
            return OpenCodeTailResult(status="db_error")
        if kind is None:
            return OpenCodeTailResult(status="unsupported_schema")

        selected: str | None = None
        schema: str | None = None
        err: str | None = None
        # Prefer v2 when both shapes exist: current OpenCode Go writes session_v2.
        try:
            if kind in {"v2", "both"}:
                selected, err = _opencode_select_session(con, "session_v2", cwd, sid)
                if selected is not None:
                    schema = "v2"
                elif err == "ambiguous":
                    return OpenCodeTailResult(status="ambiguous")
            if selected is None and kind in {"legacy", "both"}:
                selected, err = _opencode_select_session(con, "session", cwd, sid)
                if selected is not None:
                    schema = "legacy"
                elif err == "ambiguous":
                    return OpenCodeTailResult(status="ambiguous")
        except sqlite3.Error:
            # Tables exist by name but columns/shape are not queryable as expected.
            return OpenCodeTailResult(status="db_error")
        if selected is None or schema is None:
            return OpenCodeTailResult(status="missing_session")

        try:
            if schema == "v2":
                lines, activity = _opencode_read_v2(
                    con, tables, selected, n, want_activity=want_activity
                )
            else:
                lines, activity = _opencode_read_legacy(
                    con, selected, n, want_activity=want_activity
                )
        except sqlite3.Error:
            return OpenCodeTailResult(status="db_error")
        if not lines:
            return OpenCodeTailResult(
                status="empty_text",
                session_id=selected,
                schema=schema,
                lines=(),
                activity=activity,
            )
        return OpenCodeTailResult(
            status="ok",
            session_id=selected,
            schema=schema,
            lines=tuple(lines),
            activity=activity,
        )
    finally:
        con.close()


def _opencode_format_activity(activity: tuple[tuple[str, int], ...]) -> str:
    if not activity:
        return "(none)"
    return " ".join(f"{name}*{count}" for name, count in activity)


def _opencode_emit_result(
    res: OpenCodeTailResult, cwd: str, *, show_activity: bool, narrative: bool
) -> int:
    assert res.session_id is not None and res.schema is not None
    note(
        f"session {res.session_id[:8]} schema={res.schema} "
        f"project={os.path.basename(cwd) or '?'} historical (opencode)"
    )
    if show_activity:
        note(f"activity (tool names/counts only): {_opencode_format_activity(res.activity)}")
        note(
            "activity is read-only metadata; it does not include arguments, results, "
            "or reasoning, and does not prove completion"
        )
    if narrative:
        if res.status == "empty_text":
            note(
                "session verified for this exact cwd but has no assistant-visible text "
                "(tools/reasoning-only or empty); silence is not completion"
            )
        else:
            _emit(list(res.lines))
    elif res.status == "empty_text" and not show_activity:
        note("no assistant-visible text for this session")
    return EXIT_OK


def cmd_tail_opencode(args: argparse.Namespace) -> int:
    import sqlite3

    if args.pid is not None or args.follow_log:
        note("opencode supports historical output only: --pid and --follow-log are refused")
        return EXIT_USAGE
    if bool(args.latest) == bool(args.session):
        note("opencode requires exactly one of --latest or --session ID")
        return EXIT_USAGE
    if args.session and not OPENCODE_ID_RE.match(args.session):
        note("--session must be a full OpenCode session id (ses_...)")
        return EXIT_USAGE
    if not 1 <= args.lines <= MAX_LINES:
        note(f"--lines must be 1..{MAX_LINES}")
        return EXIT_USAGE
    show_activity = bool(getattr(args, "activity", False))
    activity_only = bool(getattr(args, "activity_only", False))
    if activity_only:
        show_activity = True
    watch = getattr(args, "watch", None)
    if watch is not None:
        if not OPENCODE_WATCH_MIN <= watch <= OPENCODE_WATCH_MAX:
            note(f"--watch interval must be {OPENCODE_WATCH_MIN:g}..{OPENCODE_WATCH_MAX:g} seconds")
            return EXIT_USAGE
        if args.timeout is None:
            note("--watch requires --timeout SECONDS (bounded polling; silence \u2260 completion)")
            return EXIT_USAGE
        if not 0 < args.timeout <= FOLLOW_LOG_MAX_TIMEOUT:
            note(f"--timeout must be >0 and <= {FOLLOW_LOG_MAX_TIMEOUT:g} with --watch")
            return EXIT_USAGE
    cwd = os.path.realpath(args.cwd or os.getcwd())
    db = opencode_db_path(args.opencode_db)
    # Pin the first verified session for --latest watch so later polls never
    # silently switch to a newer session that appears for the same cwd.
    bound_sid: str | None = args.session

    def once() -> OpenCodeTailResult:
        return opencode_query(db, cwd, bound_sid, args.lines, want_activity=show_activity)

    try:
        res = once()
    except (OSError, sqlite3.Error):
        res = OpenCodeTailResult(status="db_error")

    def handle(res: OpenCodeTailResult) -> int:
        if res.status == "unsupported_schema":
            note(
                "OpenCode DB schema unsupported: need session_v2+session_message "
                "(optionally session_part) or legacy session+message+part"
            )
            return EXIT_UNRESOLVED
        if res.status == "db_error":
            note(
                "OpenCode DB read failed or supported tables have unexpected shape "
                "(distinct from no matching session)"
            )
            return EXIT_UNRESOLVED
        if res.status == "ambiguous":
            note("ambiguous latest (identical timestamps)")
            return EXIT_UNRESOLVED
        if res.status == "missing_session":
            note("no verified OpenCode session for this exact cwd (fail closed)")
            return EXIT_UNRESOLVED
        if res.status in {"ok", "empty_text"}:
            return _opencode_emit_result(
                res, cwd, show_activity=show_activity, narrative=not activity_only
            )
        note("no verified OpenCode session for this exact cwd (fail closed)")
        return EXIT_UNRESOLVED

    if watch is None:
        return handle(res)

    # Bounded watch polling: re-read historical DB; never claim completion from
    # silence, process existence, or idle gaps.
    note(
        f"watch polling every {watch:g}s for up to {args.timeout:g}s "
        "(read-only; silence/process presence does not mean completion)"
    )
    deadline = time.monotonic() + float(args.timeout)
    first = handle(res)
    if first != EXIT_OK:
        return first
    if res.session_id:
        bound_sid = res.session_id
        note(f"watch bound to session {res.session_id[:8]} (exact identity pinned)")
    seen = list(res.lines)
    last_activity = res.activity if show_activity else ()
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(watch, remaining))
        try:
            nxt = once()
        except (OSError, sqlite3.Error):
            note("watch poll failed to read DB; stopping without completion claim")
            return EXIT_UNRESOLVED
        if nxt.status in {"missing_session", "unsupported_schema", "ambiguous", "db_error"}:
            return handle(nxt)
        if nxt.status not in {"ok", "empty_text"}:
            return handle(nxt)
        if bound_sid and nxt.session_id and nxt.session_id != bound_sid:
            note("watch session identity changed unexpectedly; stopping without completion claim")
            return EXIT_UNRESOLVED
        current_lines = list(nxt.lines)
        new_lines = _opencode_line_delta(seen, current_lines)
        if new_lines and not activity_only:
            _emit(new_lines)
        seen = current_lines
        if show_activity and nxt.activity != last_activity:
            note("activity (tool names/counts only): " + _opencode_format_activity(nxt.activity))
            last_activity = nxt.activity
        # empty_text / unchanged narrative: keep polling until timeout
    note(
        "watch timeout reached; timeout is not proof of completion "
        "(no task_complete signal in OpenCode historical DB)"
    )
    return EXIT_TIMEOUT


def cmd_tail(args: argparse.Namespace) -> int:
    if args.start_ticks is not None and args.agent != "codex":
        note(f"--start-ticks is only meaningful with codex --pid; {args.agent!r} refuses it")
        return EXIT_USAGE
    if getattr(args, "exact_cwd", False) and args.agent != "codex":
        note("--exact-cwd applies to codex --session only (other agents always verify cwd)")
        return EXIT_USAGE
    if args.agent == "claude":
        return cmd_tail_claude(args)
    if args.agent == "opencode":
        return cmd_tail_opencode(args)
    if args.agent != "codex":
        note(
            f"{args.agent!r} is not supported: only codex, claude and opencode (historical) "
            "have a verified native format; cursor fails closed"
        )
        return EXIT_USAGE
    if args.start_ticks is not None and (args.pid is None or args.start_ticks < 0):
        note("--start-ticks requires --pid and a non-negative value")
        return EXIT_USAGE
    if (
        sum(x is not None and x is not False for x in (args.pid, args.session, args.latest or None))
        > 1
    ):
        note("choose at most one of --latest, --pid, --session")
        return EXIT_USAGE
    if args.follow_log:
        if args.pid is not None or not (args.latest or args.session):
            note("--follow-log requires --latest or --session ID (not --pid or default)")
            return EXIT_USAGE
        if args.no_follow:
            note("--follow-log conflicts with --no-follow")
            return EXIT_USAGE
        if args.timeout is None:
            args.timeout = FOLLOW_LOG_DEFAULT_TIMEOUT
        if not 0 < args.timeout <= FOLLOW_LOG_MAX_TIMEOUT:
            note(f"--timeout must be >0 and <= {FOLLOW_LOG_MAX_TIMEOUT:g} with --follow-log")
            return EXIT_USAGE
    if not 1 <= args.lines <= MAX_LINES:
        note(f"--lines must be 1..{MAX_LINES}")
        return EXIT_USAGE
    procfs = ProcFS(args.proc_root)
    root = codex_sessions_root(args.codex_home)
    root_real = os.path.realpath(root)
    sessions = scan_sessions(root)
    attach_live(sessions, procfs, root_real)
    if getattr(args, "exact_cwd", False) and not (
        args.session and args.cwd and not args.pid and not args.latest
    ):
        note("--exact-cwd requires --session FULL_ID and an explicit --cwd")
        return EXIT_USAGE
    sel = resolve(args, sessions, procfs)
    if sel is None:
        return EXIT_UNRESOLVED
    if getattr(args, "exact_cwd", False) and (
        sel.session_id != args.session
        or sel.cwd is None
        or os.path.realpath(sel.cwd) != os.path.realpath(args.cwd)
    ):
        note("native session id/cwd do not match exactly (fail closed)")
        return EXIT_UNRESOLVED
    fd = safe_open(root_real, sel.path)
    if fd is None:
        note("session file is not a safe regular file")
        return EXIT_UNRESOLVED
    try:
        fst = os.fstat(fd)
        ino, size = fst.st_ino, fst.st_size
        history, events, offset = read_history(fd, size, args.lines)
        live = sel.live[0] if len(sel.live) == 1 and not args.follow_log else None
        note(
            f"session {sel.session_id[:8]} project={os.path.basename(sel.cwd or '') or '?'} "
            + (
                f"live {live.identity}"
                if live
                else "log-file follow only, no process identity claimed"
                if args.follow_log
                else "historical (no exact live process identity)"
            )
        )
        if not _emit(history):
            return EXIT_OK
        if "task_complete" in events and events[-1] == "task_complete":
            note("explicit task_complete event observed in the log")
        if args.follow_log:
            return follow(fd, sel, None, ino, offset, procfs, args, stop_on_complete=True)
        if args.no_follow or live is None:
            if live is None and not args.no_follow:
                note("not following: no exact live identity")
            return EXIT_OK
        return follow(fd, sel, live, ino, offset, procfs, args)
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def follow(
    fd: int,
    sel: Session,
    live: Proc | None,
    ino: int,
    offset: int,
    procfs: ProcFS,
    args: argparse.Namespace,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    stop_on_complete: bool = False,
    parse: Callable[[bytes], tuple[list[str], str | None]] = assistant_lines,
) -> int:
    """Follow the exact open file by append.

    ``live`` None = log-only mode (--follow-log): no process is claimed; ends on
    the first ``task_complete`` appended after ``offset``, timeout or rotation.
    ``parse`` maps one complete raw line to (visible lines, event marker); Claude
    passes a parser that never yields events, so only timeout/rotation end it.
    """
    deadline = None if args.timeout is None else clock() + args.timeout
    pending = b""
    dropped = False
    skipping = False  # inside an oversized record: ignore bytes up to its newline
    dev = os.fstat(fd).st_dev
    try:
        while True:
            if live is None:
                gone = False
            else:
                alive = procfs.stat_fields(live.pid)
                gone = alive is None or alive[1] != live.starttime or alive[0] in ("Z", "X")
            if deadline is not None and clock() >= deadline:
                note("follow timeout reached" + ("; process still present" if live else ""))
                return EXIT_TIMEOUT  # checked first so continuous writes cannot defeat it
            try:
                st = os.stat(sel.path, follow_symlinks=False)
            except OSError:
                st = None
            if st is None or st.st_ino != ino or st.st_dev != dev or st.st_size < offset:
                note("log rotated, replaced or truncated; stopping (not re-binding automatically)")
                return EXIT_UNRESOLVED
            if st.st_size > offset:
                data = os.pread(fd, min(st.st_size - offset, TAIL_WINDOW), offset)
                offset += len(data)
                if skipping:
                    nl = data.find(b"\n")
                    if nl < 0:
                        continue
                    data, skipping = data[nl + 1 :], False
                pending += data
                *whole, pending = pending.split(b"\n")
                if len(pending) > MAX_LINE:
                    pending, dropped, skipping = b"", True, True
                completed = False
                for raw in whole:
                    lines, ev = parse(raw)
                    if not _emit(lines):
                        return EXIT_OK
                    if ev == "task_complete":
                        note("explicit task_complete event observed in the log")
                        completed = True
                        if stop_on_complete:
                            break
                    elif ev == "task_started":
                        note("explicit task_started event observed in the log")
                if completed and stop_on_complete:
                    note("stopping at the log's task_complete event (not a success claim)")
                    return EXIT_OK
                continue  # drain before deciding liveness
            if gone and live is not None:
                note(
                    f"observed process {live.identity} no longer present (finished or replaced); "
                    "exit status unknown, and this does not by itself mean the task completed"
                )
                if dropped:
                    note("oversized lines were skipped")
                return EXIT_OK
            sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return EXIT_OK


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=prog, description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    st = sub.add_parser(
        "status",
        help="list running agent processes of the current user",
        description="List Codex, Claude Code, Cursor Agent and OpenCode processes owned by the "
        "current user (pid+start identity, project, duration, RUNNING/UNKNOWN). "
        "Read-only; no model, no signals.",
    )
    st.add_argument("--json", action="store_true", help="machine-readable output")
    st.add_argument(
        "--diagnose",
        action="store_true",
        help="print actionable diagnostics when no agents are found or states are unknown",
    )
    st.add_argument("--proc-root", default="/proc", help=argparse.SUPPRESS)
    st.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
    tl = sub.add_parser(
        "tail",
        help="show visible assistant messages of a Codex session",
        description="Print the visible assistant messages of a native Codex session "
        "(never prompts, tools, reasoning or credentials). Follows only when a live "
        "process provably holds the session file open. "
        "Exit: 0 ok/finished-observed, 2 usage, 3 unresolved/ambiguous, 4 follow timeout.",
    )
    tl.add_argument("agent", help="agent kind: codex, or claude/opencode (historical only)")
    tl.add_argument(
        "--latest",
        action="store_true",
        help="newest session of the current project/worktree (may be historical)",
    )
    tl.add_argument(
        "--pid",
        type=int,
        default=None,
        help="live Codex PID, only if its session file is provably open",
    )
    tl.add_argument(
        "--start-ticks",
        type=int,
        default=None,
        help="with --pid: require this exact /proc starttime identity",
    )
    tl.add_argument(
        "--session",
        default=None,
        help="exact session id (or unique prefix of >=8 chars)",
    )
    tl.add_argument(
        "--lines",
        type=int,
        default=DEFAULT_LINES,
        help=f"history lines (default {DEFAULT_LINES}, max {MAX_LINES})",
    )
    tl.add_argument(
        "--follow-log",
        action="store_true",
        help="with --latest/--session only: follow that exact file by append (no PID claimed); "
        "codex ends at a new task_complete or timeout; claude needs --session FULL_UUID and "
        f"ends only at timeout/rotation (default {FOLLOW_LOG_DEFAULT_TIMEOUT:g}s)",
    )
    tl.add_argument("--no-follow", action="store_true", help="print history and exit")
    tl.add_argument(
        "--exact-cwd",
        action="store_true",
        help="codex --session only: require the FULL session id and its native cwd to equal "
        "--cwd exactly, else fail closed (used by the explicit Herdr observer)",
    )
    tl.add_argument("--timeout", type=float, default=None, help="stop following after SECONDS")
    tl.add_argument("--cwd", default=None, help="project directory (default: current directory)")
    tl.add_argument(
        "--codex-home",
        default=None,
        help="Codex home (default: $CODEX_HOME or ~/.codex)",
    )
    tl.add_argument(
        "--claude-home",
        default=None,
        help="Claude home (default: $CLAUDE_CONFIG_DIR or ~/.claude)",
    )
    tl.add_argument(
        "--opencode-db",
        default=None,
        help="OpenCode SQLite DB (default: $XDG_DATA_HOME/opencode/opencode.db)",
    )
    tl.add_argument(
        "--activity",
        action="store_true",
        help="OpenCode: also report recent tool names/counts on stderr "
        "(never arguments, results, or reasoning)",
    )
    tl.add_argument(
        "--activity-only",
        action="store_true",
        help="OpenCode: report tool activity only; do not print assistant narrative text",
    )
    tl.add_argument(
        "--watch",
        type=float,
        nargs="?",
        const=OPENCODE_WATCH_DEFAULT,
        default=None,
        help="OpenCode: bounded read-only DB polling interval in seconds "
        f"(default {OPENCODE_WATCH_DEFAULT:g} when flag present; requires --timeout; "
        "silence/process presence is not completion)",
    )
    tl.add_argument("--proc-root", default="/proc", help=argparse.SUPPRESS)
    return ap


def main(
    argv: list[str] | None = None,
    default_command: str | None = None,
    prog: str | None = None,
) -> int:
    """Entry point. ``default_command`` emulates the legacy ``agent-<cmd>`` wrappers."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if default_command:
        argv = [default_command, *argv]
        prog = prog or f"agent-{default_command}"
    try:
        args = build_parser(prog).parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    try:
        return cmd_status(args) if args.command == "status" else cmd_tail(args)
    except BrokenPipeError:
        return EXIT_OK
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
