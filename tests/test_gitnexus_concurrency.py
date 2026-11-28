"""Per-index GitNexus concurrency, process identity and safe recovery.

Ported from Dotfiles v1.0.73 (``tests/bats/gitnexus/index-concurrency.bats``)
and extended for DevXKit recovery: synthetic ``/proc`` and ``lsof`` seams, no
real GitNexus, no signals and no lock removal.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from devxkit.assets import gitnexus_scripts_root

LIB = gitnexus_scripts_root() / "lib"
RUNTIME = LIB / "gitnexus_runtime.sh"
DIAG = LIB / "gitnexus_mcp_diagnostics.sh"
PREFLIGHT = gitnexus_scripts_root() / "gnx-index-preflight.sh"
SECRET = "TOPSECRET-token-value"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


class Env:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.proc = tmp / "proc"
        self.proc.mkdir()
        self.lsof = tmp / "lsof"
        self.repo = self._repo("repo")
        self.other = self._repo("other")
        self.set_lsof(1, "")

    def _repo(self, name: str) -> Path:
        root = self.tmp / name
        (root / ".gitnexus").mkdir(parents=True)
        (root / ".gitnexus" / "lbug").write_bytes(b"")
        return root

    def set_lsof(self, code: int, output: str, *, only_for: Path | None = None) -> None:
        guard = f'case "$*" in *{only_for}/*) ;; *) exit 1;; esac\n' if only_for else ""
        self.lsof.write_text(
            f'#!/usr/bin/env bash\n{guard}printf "%s" "{output}"\nexit {code}\n',
            encoding="utf-8",
        )
        self.lsof.chmod(self.lsof.stat().st_mode | stat.S_IXUSR)

    def fake_proc(self, pid: int, name: str, ppid: int, cwd: Path | None, *argv: str) -> None:
        entry = self.proc / str(pid)
        entry.mkdir()
        (entry / "status").write_text(f"Name:\t{name}\nPPid:\t{ppid}\n", encoding="utf-8")
        (entry / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        if cwd is not None:
            (entry / "cwd").symlink_to(cwd)

    def env(self, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "GNX_PROC_ROOT": str(self.proc),
                "GNX_LSOF_BIN": str(self.lsof),
                "HOME": str(self.tmp / "home"),
            }
        )
        env.update(extra)
        return env

    def bash(self, script: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env=self.env(**extra),
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )

    def inspect(self, repo: Path | None = None, **extra: str) -> subprocess.CompletedProcess[str]:
        target = repo or self.repo
        return self.bash(
            f"source '{RUNTIME}'; gitnexus_index_inspect '{target}'; "
            'echo STATE=$GNX_INDEX_STATE; printf "%s\\n" "${GNX_INDEX_REASONS[@]}"; '
            f"gitnexus_index_in_use '{target}'; echo RC=$?",
            **extra,
        )


@pytest.fixture()
def gnx(tmp_path: Path) -> Env:
    return Env(tmp_path)


# --------------------------------------------------------------- inspection


def test_unrelated_idle_mcp_does_not_block_and_never_prints_argv(gnx: Env) -> None:
    gnx.fake_proc(900, "node", 1, gnx.other, "node", "/x/gitnexus", "mcp")
    gnx.fake_proc(901, "node", 1, gnx.repo, "node", "/x/gitnexus", "mcp", f"--secret={SECRET}")

    result = gnx.inspect()

    assert "STATE=free" in result.stdout
    assert "RC=1" in result.stdout
    assert SECRET not in result.stdout + result.stderr


def test_exact_holder_blocks_with_inferred_agent_parent(gnx: Env) -> None:
    gnx.fake_proc(50, "codex", 1, gnx.other, "codex")
    gnx.fake_proc(900, "node", 50, gnx.other, "node", "/x/gitnexus", "mcp", f"--token={SECRET}")
    gnx.set_lsof(0, "p900")

    result = gnx.inspect()

    assert "STATE=busy" in result.stdout
    assert "index holder pid=900" in result.stdout
    assert "agent-parent=codex (inferred)" in result.stdout
    assert "RC=0" in result.stdout
    assert SECRET not in result.stdout


def test_writer_scoped_to_repo_blocks_and_other_repo_writer_does_not(gnx: Env) -> None:
    gnx.fake_proc(910, "node", 1, gnx.other, "node", "/x/gitnexus", "analyze", str(gnx.repo))
    assert "STATE=busy" in gnx.inspect().stdout

    shutil.rmtree(gnx.proc / "910")
    gnx.fake_proc(911, "node", 1, gnx.other, "node", "/x/gitnexus", "analyze", ".")
    assert "STATE=free" in gnx.inspect().stdout


def test_independent_indexes_are_evaluated_separately(gnx: Env) -> None:
    gnx.fake_proc(900, "node", 1, gnx.other, "node", "/x/gitnexus", "mcp")
    gnx.set_lsof(0, "p900", only_for=gnx.repo)

    assert "STATE=busy" in gnx.inspect(gnx.repo).stdout
    assert "STATE=free" in gnx.inspect(gnx.other).stdout


def test_unreadable_writer_cwd_fails_closed(gnx: Env) -> None:
    gnx.fake_proc(920, "node", 1, None, "node", "/x/gitnexus", "analyze")

    result = gnx.inspect()

    assert "STATE=unknown" in result.stdout
    assert "RC=0" in result.stdout


def test_unknown_writer_option_is_not_read_as_repository(gnx: Env) -> None:
    gnx.fake_proc(
        910, "node", 1, gnx.other, "node", "/x/gitnexus", "analyze", "--branch", "x", str(gnx.repo)
    )

    assert "STATE=unknown" in gnx.inspect().stdout


@pytest.mark.parametrize("code,stderr", [(2, ""), (1, "permission denied")])
def test_lsof_failure_or_diagnostic_fails_closed(gnx: Env, code: int, stderr: str) -> None:
    body = f'#!/usr/bin/env bash\nprintf "{stderr}" >&2\nexit {code}\n'
    gnx.lsof.write_text(body, encoding="utf-8")

    result = gnx.inspect()

    assert "STATE=unknown" in result.stdout
    assert "RC=0" in result.stdout


def test_missing_lsof_fails_closed_only_when_index_exists(gnx: Env) -> None:
    missing = str(gnx.tmp / "missing-lsof")
    assert "STATE=unknown" in gnx.inspect(GNX_LSOF_BIN=missing).stdout

    (gnx.repo / ".gitnexus" / "lbug").unlink()
    assert "STATE=free" in gnx.inspect(GNX_LSOF_BIN=missing).stdout


def test_sidecar_holder_is_inspected(gnx: Env) -> None:
    (gnx.repo / ".gitnexus" / "lbug.wal").write_bytes(b"")
    gnx.lsof.write_text(
        '#!/usr/bin/env bash\ncase "$*" in *lbug.wal*) printf "p77"; exit 0;; esac\nexit 1\n',
        encoding="utf-8",
    )

    assert "STATE=busy" in gnx.inspect().stdout


# ---------------------------------------------------------------- preflight


def _preflight(gnx: Env, repo: Path) -> dict[str, list[str]]:
    result = subprocess.run(
        ["bash", str(PREFLIGHT), str(repo)],
        capture_output=True,
        text=True,
        env=gnx.env(),
        check=False,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    parsed: dict[str, list[str]] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        parsed.setdefault(key, []).append(value)
    return parsed


def test_preflight_reports_free_busy_and_stale_lock(gnx: Env) -> None:
    assert _preflight(gnx, gnx.repo)["preflight"] == ["ok"]

    lock = gnx.repo / ".gitnexus" / "lbug.lock"
    lock.write_bytes(b"")
    stale = _preflight(gnx, gnx.repo)
    assert stale["preflight"] == ["sidecar"]
    assert stale["sidecar"] == ["lbug.lock"]
    assert lock.exists(), "preflight must never remove a lock"

    gnx.set_lsof(0, "p5")
    assert _preflight(gnx, gnx.repo)["preflight"] == ["busy"]


def test_preflight_usage_error(gnx: Env) -> None:
    result = subprocess.run(
        ["bash", str(PREFLIGHT)], capture_output=True, text=True, env=gnx.env(), check=False
    )
    assert result.returncode == 2


# ----------------------------------------------------------------- recovery


def _git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)


def _recover(gnx: Env, repo: Path) -> subprocess.CompletedProcess[str]:
    called = gnx.tmp / f"analyze-called-{repo.name}"
    return gnx.bash(
        f"source '{RUNTIME}'; source '{DIAG}'; "
        f"fake_analyze() {{ : > '{called}'; }}; "
        f"gitnexus_write_refresh_pending lock-active abc '{repo}' && "
        f"gitnexus_refresh_pending_run '{repo}' fake_analyze; echo RC=$?"
    )


def test_recovery_busy_keeps_marker_and_never_terminates(gnx: Env) -> None:
    _git_repo(gnx.repo)
    gnx.fake_proc(900, "node", 1, gnx.other, "node", "/x/gitnexus", "mcp")
    gnx.set_lsof(0, "p900")

    result = _recover(gnx, gnx.repo)

    assert "BUSY: this index is in use" in result.stdout
    assert "No process was terminated" in result.stdout
    assert "RC=1" in result.stdout
    assert (gnx.repo / ".git" / "gitnexus-refresh-pending").is_file()
    assert not (gnx.tmp / "analyze-called-repo").exists()
    assert (gnx.proc / "900").is_dir()


def test_recovery_stale_lock_is_refused_without_deleting(gnx: Env) -> None:
    _git_repo(gnx.repo)
    lock = gnx.repo / ".gitnexus" / "lbug.lock"
    lock.write_bytes(b"")

    result = _recover(gnx, gnx.repo)

    assert "STALE_LOCK" in result.stdout
    assert "RC=1" in result.stdout
    assert lock.exists()
    assert (gnx.repo / ".git" / "gitnexus-refresh-pending").is_file()
    assert not (gnx.tmp / "analyze-called-repo").exists()


def test_recovery_unknown_evidence_fails_closed(gnx: Env) -> None:
    _git_repo(gnx.repo)
    gnx.lsof.write_text("#!/usr/bin/env bash\nexit 2\n", encoding="utf-8")

    result = _recover(gnx, gnx.repo)

    assert "UNKNOWN: index inspection incomplete" in result.stdout
    assert not (gnx.tmp / "analyze-called-repo").exists()


def test_recovery_proceeds_on_free_index_despite_busy_sibling(gnx: Env) -> None:
    _git_repo(gnx.repo)
    _git_repo(gnx.other)
    gnx.fake_proc(900, "node", 1, gnx.repo, "node", "/x/gitnexus", "mcp")
    gnx.set_lsof(0, "p900", only_for=gnx.other)

    result = _recover(gnx, gnx.repo)

    assert "Pending marker cleared." in result.stdout, result.stdout + result.stderr
    assert "RC=0" in result.stdout
    assert (gnx.tmp / "analyze-called-repo").exists()
    assert not (gnx.repo / ".git" / "gitnexus-refresh-pending").exists()

    blocked = _recover(gnx, gnx.other)
    assert "BUSY" in blocked.stdout
    assert not (gnx.tmp / "analyze-called-other").exists()


def test_marker_path_resolves_linked_worktree_git_dir(gnx: Env, tmp_path: Path) -> None:
    main = tmp_path / "main"
    _git_repo(main)
    for args in (
        ["-c", "user.name=t", "-c", "user.email=test@example.invalid", "commit", "-q"],
        ["worktree", "add", "-q", str(tmp_path / "wt")],
    ):
        extra = ["--allow-empty", "-m", "init"] if "commit" in args else []
        subprocess.run(["git", "-C", str(main), *args, *extra], check=True)
    worktree = tmp_path / "wt"

    result = gnx.bash(f"source '{DIAG}'; gitnexus_refresh_pending_path '{worktree}'")

    assert result.returncode == 0
    marker = Path(result.stdout.strip())
    assert marker.name == "gitnexus-refresh-pending"
    assert marker.parent.is_dir()
    assert (worktree / ".git").is_file()


# ------------------------------------------------------- identity and dedupe


def _canonical(gnx: Env) -> Path:
    real = gnx.tmp / "npm" / "bin" / "gitnexus"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    link = gnx.tmp / "home" / ".local" / "bin" / "gitnexus"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    return link


def test_mcp_identity_uses_resolved_launcher_not_substring(gnx: Env) -> None:
    link = _canonical(gnx)
    fixture = "\n".join(
        [
            f"11|1|{gnx.repo}|10|node {link} mcp",
            f"12|1|{gnx.repo}|10|bash -c echo {link} mcp",
            f"13|1|{gnx.repo}|10|node /elsewhere/gitnexus mcp",
        ]
    )

    result = gnx.bash(
        f"source '{DIAG}'; gitnexus_mcp_collect_processes | cut -f1",
        GITNEXUS_MCP_PROCESS_FIXTURE=fixture,
    )

    assert result.stdout.split() == ["11"]


def test_dedupe_never_suggests_termination(gnx: Env) -> None:
    link = _canonical(gnx)
    home = gnx.tmp / "home"
    fixture = "\n".join(
        [f"21|1|{gnx.repo}|10|node {link} mcp", f"22|1|{home}|10|node {link} mcp --x={SECRET}"]
    )

    result = gnx.bash(
        f"cd '{gnx.repo}'; source '{DIAG}'; gitnexus_mcp_dedupe_suggest '{gnx.repo}'; "
        f"gitnexus_mcp_status_print '{gnx.repo}'",
        GITNEXUS_MCP_PROCESS_FIXTURE=fixture,
    )

    assert result.returncode == 0
    assert "kill" not in result.stdout.lower()
    assert "Do not terminate a process solely because its CWD differs." in result.stdout
    assert "not index ownership" in result.stdout
    assert SECRET not in result.stdout


def test_helpers_contain_no_signal_or_lock_removal_primitives() -> None:
    for script in [*gitnexus_scripts_root().glob("*.sh"), RUNTIME, DIAG]:
        text = script.read_text(encoding="utf-8")
        code = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith(("#", "echo"))
        )
        for forbidden in ("kill ", "pkill", "killall", "rm -rf"):
            assert forbidden not in code, f"{script.name}: {forbidden!r}"
        for line in code.splitlines():
            if "rm " in line:
                assert "lbug" not in line and ".gitnexus" not in line, f"{script.name}: {line}"


# ------------------------------------------------------------- dotfiles layout


def test_dotfiles_nix_checkout_detection(tmp_path: Path) -> None:
    root = tmp_path / "dotfiles"
    for rel in ("flake.nix", "AGENTS.md", "nix/modules/pkc.nix"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("", encoding="utf-8")
    script = f"source '{RUNTIME}'; _gnx_is_dotfiles_checkout '{root}'; echo RC=$?"

    def run() -> str:
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=False
        ).stdout

    assert "RC=1" in run()
    (root / "docs").mkdir()
    (root / "docs" / "GITNEXUS_OPERATIONAL_POLICY.md").write_text("", encoding="utf-8")
    assert "RC=0" in run()
    (root / ".chezmoi.toml").write_text("", encoding="utf-8")
    assert "RC=0" in run()
