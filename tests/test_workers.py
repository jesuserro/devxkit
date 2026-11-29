"""Distributed workers: explicit profiles, fixed probes, transport-vs-PASS.

The SSH transport is exercised through a fake ``ssh`` executable that asserts
the forced noninteractive options and answers the fixed probe/CI templates
with canned data — no SSH server is configured, started or contacted, and
nothing scans the network. The local transport runs the *real* same-contract
``devxkit ci`` commands against a disposable Git fixture.
"""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.workers import probe as probe_mod
from devxkit.workers import runner, transport
from devxkit.workers.policy import WorkersPolicyError, load_policy, parse_policy

cli = CliRunner()
SHA_A = "a" * 40
SHA_B = "b" * 40
HOST = "lab-a"
SSH_PATH = "/srv/checkouts/devxkit"
ORIGIN = "git@github.com:jesuserro/devxkit.git"

FAKE_SSH = r"""#!/usr/bin/env bash
set -u
log="${FAKE_SSH_LOG:?}"
printf '%s\n' "$*" >>"$log"
batch=0; strict=0
for arg in "$@"; do
  [[ "$arg" == "BatchMode=yes" ]] && batch=1
  [[ "$arg" == "StrictHostKeyChecking=yes" ]] && strict=1
done
if [[ "$batch$strict" != "11" ]]; then
  echo "fake ssh: BatchMode/StrictHostKeyChecking missing" >&2
  exit 98
fi
[[ -n "${FAKE_SSH_FAIL:-}" ]] && { echo "ssh: connect to host failed" >&2; exit 255; }
[[ -n "${FAKE_SSH_HANG:-}" ]] && exec sleep 300
cmd="${*: -1}"
case "$cmd" in
  *"rev-parse --show-toplevel") printf '%s\n' "${FAKE_ROOT:-/srv/checkouts/devxkit}" ;;
  *"--git-common-dir") printf '%s\n' "${FAKE_ROOT:-/srv/checkouts/devxkit}/.git" ;;
  *"rev-parse HEAD") printf '%s\n' "${FAKE_HEAD:?}" ;;
  *"symbolic-ref -q --short HEAD")
    [[ -n "${FAKE_SSH_DETACHED:-}" ]] && exit 1
    printf '%s\n' "${FAKE_BRANCH:-main}" ;;
  *"status --porcelain=v1 --untracked-files=all")
    [[ -n "${FAKE_SSH_FLOOD:-}" ]] && { head -c 1048576 /dev/zero | tr '\0' 'x'; exit 0; }
    printf '%b' "${FAKE_STATUS:-}" ;;
  *"remote get-url origin")
    [[ -n "${FAKE_SSH_NO_ORIGIN:-}" ]] && exit 1
    printf '%s\n' "${FAKE_ORIGIN_URL:-git@github.com:jesuserro/devxkit.git}" ;;
  *"devxkit ci run --expected-head"*) printf '%b' "${FAKE_CI_RUN_JSON:?}" ;;
  *"devxkit ci status"*) printf '%b' "${FAKE_CI_STATUS_JSON:?}" ;;
  *) echo "fake ssh: unexpected command: $cmd" >&2; exit 97 ;;
esac
"""


def git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


def fake_bin(tmp_path: Path) -> tuple[Path, Path]:
    """Install the fake ssh executable; returns (bindir, call log path)."""
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(0o755)
    return bin_dir, bin_dir / "ssh-calls.log"


def profiles_toml(tmp_path: Path, local_path: str | None) -> Path:
    text = (
        "[devxkit.workers]\nschema_version = 1\n\n"
        f'[[devxkit.workers.profiles]]\nname = "lab"\ntransport = "ssh"\n'
        f'host = "{HOST}"\npath = "{SSH_PATH}"\n'
    )
    if local_path:
        text += (
            f'\n[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\n'
            f'path = "{local_path}"\n'
        )
    path = tmp_path / "workers.toml"
    path.write_text(text)
    return path


def ci_fixture(tmp_path: Path) -> tuple[Path, str]:
    """A disposable clean Git repo with a committed one-command CI contract."""
    root = tmp_path / "fixture-repo"
    root.mkdir()
    (root / ".project.toml").write_text(
        '[project]\nname = "workers-fixture"\n\n[devxkit.agent.validation]\ncommands = ["true"]\n'
    )
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".project.toml")
    git(root, "commit", "-q", "-m", "init")
    return root.resolve(), git(root, "rev-parse", "HEAD")


def ci_pass_json(expected_head: str, *, result: str = "pass") -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "generator": "devxkit ci",
            "kind": "local_ci_run",
            "run_id": "20260101T000000Z-abcdef123456-a1b2c3",
            "state": "complete",
            "result": result,
            "expected_head": expected_head,
            "head": expected_head,
            "final_head": expected_head,
            "final_tree": "c" * 40,
            "steps": [{"index": 1, "command": "true", "status": result, "exit_code": 0}],
        }
    )


def ci_status_json(found: bool, *, result: str = "pass", matches: bool = True) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "generator": "devxkit ci status",
            "kind": "local_ci_status",
            "found": found,
            "matches_current_head": matches if found else None,
            "problem": None if found else "no local CI evidence",
            "evidence": (
                {
                    "run_id": "20260101T000000Z-abcdef123456-a1b2c3",
                    "state": "complete",
                    "result": result,
                    "final_head": SHA_A,
                    "steps": [{"index": 1, "status": result, "log": {"sha256": "d" * 64}}],
                }
                if found
                else None
            ),
        }
    )


def setup_ssh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **fake_env: str) -> Path:
    bin_dir, log = fake_bin(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    for key, value in fake_env.items():
        monkeypatch.setenv(f"FAKE_{key}", value)
    return log


def invoke(*args: str) -> object:
    return cli.invoke(app, ["workers", *args])


def out_json(result: object) -> dict:
    return json.loads(result.stdout)


# ------------------------------------------------------------------- policy


def test_profiles_must_be_declared_explicitly() -> None:
    from tomllib import loads

    base = "[devxkit.workers]\nschema_version = 1\n"
    profile = (
        '[[devxkit.workers.profiles]]\nname = "lab"\ntransport = "ssh"\n'
        f'host = "{HOST}"\npath = "{SSH_PATH}"\n'
    )
    for text, needle in [
        ("", "missing"),
        (base + profile, ""),  # valid
        ("[devxkit.workers]\nschema_version = 2\n" + profile, "schema_version"),
        (base + profile + "bogus = 1\n", "unknown"),
        (base + "profiles = []\n", "at least one"),
        (base + profile + profile, "duplicate"),
    ]:
        if needle:
            with pytest.raises(WorkersPolicyError, match=needle):
                parse_policy(loads(text))


def test_profile_fields_are_strictly_bounded() -> None:
    from tomllib import loads

    def check(profile: str, needle: str) -> None:
        text = "[devxkit.workers]\nschema_version = 1\n\n[[devxkit.workers.profiles]]\n" + profile
        with pytest.raises(WorkersPolicyError, match=needle):
            parse_policy(loads(text))

    ok_ssh = f'name = "lab"\ntransport = "ssh"\nhost = "{HOST}"\npath = "{SSH_PATH}"\n'
    for bad, needle in [
        ('name = "lab"\ntransport = "carrier-pigeon"\npath = "/srv/x"\n', "transport"),
        ('name = "Lab"\ntransport = "local"\npath = "/srv/x"\n', "name"),
        ('name = "lab"\ntransport = "ssh"\npath = "/srv/x"\n', "host"),
        # local profiles never carry a host
        (
            f'name = "lab"\ntransport = "local"\nhost = "{HOST}"\npath = "/srv/x"\n',
            "unknown keys",
        ),
        # paths: relative, spaces, shell metacharacters and ".." are all refused
        ('name = "lab"\ntransport = "local"\npath = "srv/x"\n', "path"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/my repo"\n', "path"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/x;touch-pwned"\n', "path"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/$(id)"\n', "path"),
        # traversal segments are refused even though dot-leading dirs are not
        ('name = "lab"\ntransport = "local"\npath = "/srv/../etc"\n', "traversal"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/./x"\n', "traversal"),
        # hosts: connection details are never aliases
        (
            f'name = "lab"\ntransport = "ssh"\nhost = "user@{HOST}"\npath = "/srv/x"\n',
            "host",
        ),
        ('name = "lab"\ntransport = "ssh"\nhost = "lab-a:2222"\npath = "/srv/x"\n', "host"),
        (
            'name = "lab"\ntransport = "ssh"\nhost = "lab-a -oProxyCommand=evil"\n'
            'path = "/srv/x"\n',
            "host",
        ),
    ]:
        check(bad, needle)
    # the valid ssh profile parses, and dot-leading checkout directories stay
    # allowed (only the exact "." / ".." segments are traversal-unsafe)
    policy = parse_policy(
        loads("[devxkit.workers]\nschema_version = 1\n\n[[devxkit.workers.profiles]]\n" + ok_ssh)
    )
    assert policy.by_name("lab").host == HOST
    dotted = parse_policy(
        loads(
            "[devxkit.workers]\nschema_version = 1\n\n[[devxkit.workers.profiles]]\n"
            'name = "dots"\ntransport = "local"\npath = "/home/u/.agent-runs/repo"\n'
        )
    )
    assert dotted.by_name("dots").path == "/home/u/.agent-runs/repo"


def test_load_policy_refuses_symlink_and_oversize(tmp_path: Path) -> None:
    real = tmp_path / "real.toml"
    real.write_text("[devxkit.workers]\nschema_version = 1\nprofiles = []\n")
    link = tmp_path / "link.toml"
    link.symlink_to(real)
    with pytest.raises(WorkersPolicyError, match="symlink"):
        load_policy(link)
    big = tmp_path / "big.toml"
    big.write_text("x = '" + "y" * (65 * 1024) + "'\n")
    with pytest.raises(WorkersPolicyError, match="exceed"):
        load_policy(big)


# --------------------------------------------------------------- transport


def test_ssh_argv_forces_batch_mode_strict_keys_and_bounded_connect() -> None:
    argv = transport.ssh_argv(HOST, "git rev-parse HEAD")
    assert argv[:9] == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=10",
        "--",
        HOST,
    ]
    assert argv[9] == "git rev-parse HEAD"


def test_workers_package_never_uses_a_shell_or_reads_credentials() -> None:
    forbidden_attrs = {"system", "popen", "getenv"}
    for source in Path("src/devxkit/workers").glob("*.py"):
        tree = ast.parse(source.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden_attrs, (source.name, node.attr)
            if isinstance(node, ast.keyword) and node.arg == "shell":
                raise AssertionError(f"{source.name}: shell argument")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "API_KEY" not in node.value.upper(), (source.name, node.value)


def test_unvalidated_path_is_refused_at_template_build_time() -> None:
    with pytest.raises(transport.TransportStartError):
        transport.validate_template_path("/srv/$(reboot)")


# -------------------------------------------------------------------- plan


def test_plan_without_declared_profiles_refuses() -> None:
    # The repository contract has no [devxkit.workers] table: default refusal.
    result = invoke("plan")
    assert result.exit_code == 1
    assert "declare [devxkit.workers] explicitly" in result.stderr


def test_plan_lists_profiles_and_the_exact_fixed_commands(tmp_path: Path) -> None:
    root, _head = ci_fixture(tmp_path)
    result = invoke("plan", "--profiles", str(profiles_toml(tmp_path, str(root))), "--json")
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["read_only"] and payload["launched"] is False
    names = {p["name"]: p for p in payload["profiles"]}
    assert names["lab"]["fixed_run"] == (
        f"cd {SSH_PATH} && devxkit ci run --expected-head SHA --json"
    )
    assert names["home"]["fixed_run"].startswith("devxkit ci run --expected-head SHA --json")
    assert names["lab"]["host"] == HOST and names["home"]["host"] is None


def test_unknown_profile_is_refused_with_declared_names(tmp_path: Path) -> None:
    result = invoke(
        "status", "--profile", "ghost", "--profiles", str(profiles_toml(tmp_path, None))
    )
    assert result.exit_code == 1
    assert "unknown_profile: ghost" in result.stderr


# ------------------------------------------------------- status: fake ssh


def test_status_over_fake_ssh_verifies_identity_and_forced_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, STATUS="")
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["probe"]["verdict"] == "reachable"
    assert payload["read_only"] is True
    checkout = payload["checkout"]
    assert checkout["verdict"] == "verified"
    assert checkout["root"] == SSH_PATH
    assert checkout["head"] == SHA_A
    assert payload["head_matches"] is True
    assert checkout["origin_url"] == ORIGIN
    assert checkout["origin_matches_caller"] is True  # same owner/repo as the caller
    assert checkout["dirty"] is False
    calls = log.read_text().splitlines()
    assert len(calls) == 6  # the fixed closed probe set, nothing else
    for call in calls:
        assert "BatchMode=yes" in call and "StrictHostKeyChecking=yes" in call
        assert f"-- {HOST} git --no-optional-locks -C {SSH_PATH}" in call


def test_status_transport_failure_is_unknown_never_fail_or_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, SSH_FAIL="1", HEAD=SHA_A)
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 3  # HOLD: unknown, not a verified failure
    payload = out_json(result)
    assert payload["probe"]["verdict"] == "transport_error"
    assert payload["checkout"] is None


def test_status_timeout_is_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup_ssh(monkeypatch, tmp_path, SSH_HANG="1", HEAD=SHA_A)
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--timeout",
        "2",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 3
    payload = out_json(result)
    assert payload["probe"]["verdict"] == "timeout"
    assert payload["probe"]["duration_seconds"] < 30


def test_status_output_is_capped_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, SSH_FLOOD="1")
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    # A status stream beyond the cap cannot prove cleanliness: refused, never
    # a silently partial parse, and never a PASS-shaped answer.
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["probe"]["output_truncated"] is True
    assert payload["checkout"]["verdict"] == "unreadable"
    assert any("status_output_exceeded_cap" in r for r in payload["checkout"]["reasons"])


def test_status_reports_detached_dirty_and_missing_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        SSH_DETACHED="1",
        SSH_NO_ORIGIN="1",
        STATUS=" M f.txt\\n?? other.txt\\n",
    )
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 0
    checkout = out_json(result)["checkout"]
    assert checkout["detached"] is True and checkout["branch"] is None
    assert checkout["origin_url"] is None and checkout["origin_matches_caller"] is None
    assert checkout["dirty"] is True and checkout["dirty_count"] == 2


def test_status_expected_head_mismatch_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A)
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--expected-head",
        SHA_B,
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["head_matches"] is False
    assert payload["checkout"]["verdict"] == "mismatch"


def test_status_refuses_a_non_sha_expected_head(tmp_path: Path) -> None:
    result = invoke(
        "status",
        "--profile",
        "lab",
        "--expected-head",
        "abc",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
    )
    assert result.exit_code == 1
    assert "expected_head_must_be_full_sha" in result.stdout


# ------------------------------------------------------ status: local real


def test_status_local_real_checkout(tmp_path: Path) -> None:
    root, head = ci_fixture(tmp_path)
    result = invoke(
        "status",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    checkout = out_json(result)["checkout"]
    assert checkout["verdict"] == "verified"
    assert checkout["head"] == head
    assert checkout["dirty"] is False
    assert checkout["common_dir"].startswith(str(root))
    assert checkout["origin_url"] is None  # fixture has no origin remote


def test_status_local_root_mismatch_and_missing_checkout(tmp_path: Path) -> None:
    root, _head = ci_fixture(tmp_path)
    # A subdirectory of the real root is not the declared checkout root.
    sub = root / "sub"
    sub.mkdir()
    profiles = tmp_path / "bad.toml"
    profiles.write_text(
        "[devxkit.workers]\nschema_version = 1\n\n"
        f'[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\npath = "{sub}"\n'
    )
    result = invoke("status", "--profile", "home", "--profiles", str(profiles), "--json")
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["checkout"]["verdict"] == "mismatch"
    assert any("checkout_root_mismatch" in r for r in payload["checkout"]["reasons"])

    gone = tmp_path / "no-such-checkout"
    profiles2 = tmp_path / "gone.toml"
    profiles2.write_text(
        "[devxkit.workers]\nschema_version = 1\n\n"
        f'[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\npath = "{gone}"\n'
    )
    result = invoke("status", "--profile", "home", "--profiles", str(profiles2), "--json")
    assert result.exit_code == 1
    assert out_json(result)["checkout"]["verdict"] == "unreadable"


# ------------------------------------------------ run: local real contract


@pytest.fixture
def local_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, str, Path]:
    """Clean fixture repo + hermetic evidence state + resolvable devxkit."""
    root, head = ci_fixture(tmp_path)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}:{os.environ['PATH']}")
    return root, head, state


def test_run_local_dry_run_shows_exact_command_and_executes_nothing(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, head, state = local_env
    result = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["executed"] is False and payload["dry_run"] is True
    argv = payload["would_execute"]
    # the local fixed command is an argv list naming the exact CI contract
    assert isinstance(argv, list)
    assert argv[0].endswith("devxkit")
    assert argv[1:] == ["ci", "run", "--expected-head", head, "--json"]
    assert not state.exists()


def test_run_local_real_ci_pass_is_parsed_not_transport_equated(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, head, state = local_env
    result = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--confirm",
        "--timeout",
        "120",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["executed"] is True
    assert payload["outcome"] == "pass"
    assert payload["basis"] == "parsed_ci_result_json"
    assert payload["head_after_run"] == head
    ci = payload["ci"]
    assert ci["result"] == "pass" and ci["state"] == "complete"
    assert ci["final_head"] == head and ci["expected_head"] == head
    assert ci["run_id"] and ci["evidence_dir"]
    # Real evidence exists on disk, outside the worktree, private to this user.
    evidence = Path(ci["evidence_dir"])
    assert state in evidence.parents
    record = json.loads((evidence / "result.json").read_text())
    assert record["result"] == "pass" and record["final_head"] == head
    assert stat.S_IMODE(evidence.stat().st_mode) == 0o700
    # The contract never claims a reservation: no routing state appeared.
    assert not (state / "devxkit" / "routing").exists()


def test_run_local_refuses_dirty_checkout_before_execution(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, head, state = local_env
    (root / "scratch.txt").write_text("uncommitted\n")
    result = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["executed"] is False
    assert any("dirty_worktree" in r for r in payload["refused"])
    assert not state.exists()  # nothing executed, no evidence written


def test_run_local_refuses_head_mismatch_before_execution(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, _head, state = local_env
    result = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["executed"] is False
    assert any("head_mismatch" in r for r in payload["refused"])
    assert not state.exists()


def test_run_local_without_devxkit_resolution_is_refused(
    local_env: tuple[Path, str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, head, _state = local_env
    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    result = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 1
    assert "devxkit_not_resolved" in result.stdout


# --------------------------------------------------------- run: fake ssh


def test_run_ssh_dry_run_probes_but_never_executes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A)
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["executed"] is False and payload["dry_run"] is True
    assert (
        payload["would_execute"]
        == f"cd {SSH_PATH} && devxkit ci run --expected-head {SHA_A} --json"
    )
    calls = log.read_text().splitlines()
    assert calls  # the read-only probes ran
    assert not any("devxkit ci run" in c for c in calls)  # execution never did


def test_run_ssh_parsed_pass_is_pass_with_basis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A))
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["outcome"] == "pass"
    assert payload["basis"] == "parsed_ci_result_json"
    assert payload["transport_result"]["exit_code"] == 0
    assert payload["note"].startswith(
        "a transport exit (even 0) is never treated as validation PASS"
    )
    assert any(
        f"cd {SSH_PATH} && devxkit ci run --expected-head {SHA_A} --json" in c
        for c in log.read_text().splitlines()
    )


def test_run_ssh_transport_exit_zero_with_garbage_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON="definitely not json")
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 3  # unknown, never PASS, never a verified FAIL
    payload = out_json(result)
    assert payload["outcome"] == "unknown" and payload["executed"] is True


def test_run_ssh_parsed_fail_is_failed_not_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A, result="fail"))
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["outcome"] == "failed"
    assert any("ci_result" in r for r in payload["reasons"])


def test_run_ssh_parsed_refusal_is_refused_with_reasons(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        CI_RUN_JSON=json.dumps(
            {"result": "refused", "reasons": ["dirty_worktree: uncommitted changes"]}
        ),
    )
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["outcome"] == "refused"
    assert any("dirty_worktree" in r for r in payload["reasons"])


def test_run_ssh_transport_error_is_hold_before_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, SSH_FAIL="1", HEAD=SHA_A)
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 3
    payload = out_json(result)
    assert payload["outcome"] == "transport_error"
    assert payload["executed"] is False


def test_run_ssh_final_head_differs_from_expected_is_not_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # CI says "pass" but at a different HEAD: still not PASS at the expected head.
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_B))
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["outcome"] == "failed"
    assert any("ci_final_head_differs" in r for r in payload["reasons"])


def test_run_pass_requires_stable_head_after_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parsed PASS whose HEAD moves afterwards is reported as drift, never PASS."""
    probe_calls = {"n": 0}

    def fake_probe(_profile, _timeout, **_kwargs):
        probe_calls["n"] += 1
        head = SHA_A if probe_calls["n"] < 2 else SHA_B  # moves after the run
        return {
            "schema_version": 1,
            "probe": {
                "verdict": "reachable",
                "reasons": [],
                "duration_seconds": 0.1,
                "output_truncated": False,
            },
            "checkout": {
                "verdict": "verified",
                "reasons": [],
                "head": head,
                "dirty": False,
                "root": SSH_PATH,
                "declared_path": SSH_PATH,
            },
        }

    def fake_run_ssh(_host, _remote_command, **_kwargs):
        return transport.TransportResult(
            exit_code=0,
            stdout=ci_pass_json(SHA_A).encode(),
            truncated=False,
            timed_out=False,
            duration_seconds=0.1,
            start_error=None,
        )

    monkeypatch.setattr(runner.probe_mod, "probe", fake_probe)
    monkeypatch.setattr(runner.transport, "run_ssh", fake_run_ssh)
    profile = parse_policy(
        {
            "devxkit": {
                "workers": {
                    "schema_version": 1,
                    "profiles": [
                        {"name": "lab", "transport": "ssh", "host": HOST, "path": SSH_PATH}
                    ],
                }
            }
        }
    ).by_name("lab")
    payload = runner.run(profile, SHA_A, confirm=True, timeout=30, caller_root=None)
    assert payload["outcome"] == "post_run_head_drift"
    assert any("head moved after the run" in r for r in payload["reasons"])


# ------------------------------------------------------- evidence retrieval


def test_evidence_local_retrieves_real_pass(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, head, _state = local_env
    run = invoke(
        "run",
        "--profile",
        "home",
        "--expected-head",
        head,
        "--confirm",
        "--timeout",
        "120",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert run.exit_code == 0, run.stdout + run.stderr
    result = invoke(
        "evidence",
        "--profile",
        "home",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["outcome"] == "retrieved" and payload["found"] is True
    assert payload["verified_pass_at_current_head"] is True
    evidence = payload["evidence"]
    assert evidence["result"] == "pass"
    # digests only: step log references are hashes/sizes, never log contents
    step = evidence["steps"][0]
    assert "log" in step and set(step["log"]) == {"file", "bytes", "sha256"}


def test_evidence_local_without_evidence_is_refused_not_unknown(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    root, _head, state = local_env
    result = invoke(
        "evidence",
        "--profile",
        "home",
        "--profiles",
        str(profiles_toml(tmp_path, str(root))),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["outcome"] == "retrieved" and payload["found"] is False
    assert payload["verified_pass_at_current_head"] is False
    assert not (state / "devxkit").exists()


def test_evidence_ssh_parsed_pass_and_run_id_passthrough(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(
        monkeypatch, tmp_path, HEAD=SHA_A, CI_STATUS_JSON=ci_status_json(True, result="pass")
    )
    result = invoke(
        "evidence",
        "--profile",
        "lab",
        "--run-id",
        "20260101T000000Z-abcdef123456-a1b2c3",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["verified_pass_at_current_head"] is True
    assert any("devxkit ci status --run-id" in c for c in log.read_text().splitlines())


def test_evidence_ssh_refuses_injection_shaped_run_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A)
    result = invoke(
        "evidence",
        "--profile",
        "lab",
        "--run-id",
        "x; rm -rf /",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
    )
    assert result.exit_code == 1
    assert "invalid_run_id" in result.stdout


def test_evidence_ssh_found_but_not_pass_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_STATUS_JSON=ci_status_json(True, result="fail"))
    result = invoke(
        "evidence",
        "--profile",
        "lab",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 1
    payload = out_json(result)
    assert payload["found"] is True and payload["verified_pass_at_current_head"] is False


def test_evidence_ssh_transport_error_is_hold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, SSH_FAIL="1", HEAD=SHA_A)
    result = invoke(
        "evidence",
        "--profile",
        "lab",
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    assert result.exit_code == 3
    assert out_json(result)["outcome"] == "transport_error"


def test_human_output_keeps_the_transport_label(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_STATUS_JSON=ci_status_json(True))
    result = invoke(
        "evidence", "--profile", "lab", "--profiles", str(profiles_toml(tmp_path, None))
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "devxkit workers evidence: lab [ssh] probe=reachable" in result.stdout
    assert "[{'exit_code'" not in result.stdout  # transport evidence never replaces the label


# --------------------------------------------------------------- contracts


def test_payloads_state_the_non_owning_effects_contract() -> None:
    assert "never claims" in runner.RUN_EFFECTS
    assert "no model call" in probe_mod.PROBE_EFFECTS
    assert "never treated as validation PASS" in runner.TRANSPORT_NOTE


def test_probe_reachable_and_verified_helpers() -> None:
    assert probe_mod.reachable({"probe": {"verdict": "reachable"}}) is True
    assert probe_mod.verified({"checkout": {"verdict": "verified"}}) is True
