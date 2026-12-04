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
REPO = "jesuserro/devxkit"
ORIGIN = "git@github.com:jesuserro/devxkit.git"
TREE = "c" * 40
CONFIG_SHA = "e" * 64
FORCED_SSH_OPTIONS = (
    "BatchMode=yes",
    "StrictHostKeyChecking=yes",
    "ConnectTimeout=10",
    "ForwardAgent=no",
    "ForwardX11=no",
    "ClearAllForwardings=yes",
    "PermitLocalCommand=no",
)

FAKE_SSH = r"""#!/usr/bin/env bash
set -u
log="${FAKE_SSH_LOG:?}"
printf '%s\n' "$*" >>"$log"
seen=0
for arg in "$@"; do
  case "$arg" in
    BatchMode=yes|StrictHostKeyChecking=yes|ConnectTimeout=10|ForwardAgent=no) seen=$((seen+1)) ;;
    ForwardX11=no|ClearAllForwardings=yes|PermitLocalCommand=no) seen=$((seen+1)) ;;
  esac
done
if [[ "$seen" != "7" ]]; then
  echo "fake ssh: a forced noninteractive/no-forwarding option is missing" >&2
  exit 98
fi
[[ -n "${FAKE_SSH_FAIL:-}" ]] && { echo "ssh: connect to host failed" >&2; exit 255; }
[[ -n "${FAKE_SSH_HANG:-}" ]] && exec sleep 300
cmd="${*: -1}"
case "$cmd" in
  *"rev-parse --show-toplevel") printf '%s\n' "${FAKE_ROOT:-/srv/checkouts/devxkit}" ;;
  *"--git-common-dir") printf '%s\n' "${FAKE_COMMON:-${FAKE_ROOT:-/srv/checkouts/devxkit}/.git}" ;;
  *"rev-parse HEAD") printf '%s\n' "${FAKE_HEAD:?}" ;;
  *"log -1 --format=%T HEAD") printf '%s\n' "${FAKE_TREE:-$(printf '%040d' 0 | tr 0 c)}" ;;
  *"symbolic-ref -q --short HEAD")
    [[ -n "${FAKE_SSH_DETACHED:-}" ]] && exit 1
    printf '%s\n' "${FAKE_BRANCH:-main}" ;;
  *"status --porcelain=v1 --untracked-files=all")
    [[ -n "${FAKE_SSH_FLOOD:-}" ]] && { head -c 1048576 /dev/zero | tr '\0' 'x'; exit 0; }
    printf '%b' "${FAKE_STATUS:-}" ;;
  *"remote get-url origin")
    [[ -n "${FAKE_SSH_NO_ORIGIN:-}" ]] && exit 1
    printf '%s\n' "${FAKE_ORIGIN_URL:-git@github.com:jesuserro/devxkit.git}" ;;
  *"devxkit route status"*) printf '%b' "${FAKE_ROUTE_JSON:?}" ;;
  *"devxkit ci run --expected-head"*)
    [[ -n "${FAKE_CI_FAIL:-}" ]] && { echo "Connection reset by peer" >&2; exit 255; }
    [[ -n "${FAKE_CI_HANG:-}" ]] && exec sleep 300
    printf '%b' "${FAKE_CI_RUN_JSON:?}"
    exit "${FAKE_CI_EXIT:-0}" ;;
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
    bin_dir.mkdir(exist_ok=True)
    ssh = bin_dir / "ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(0o755)
    return bin_dir, bin_dir / "ssh-calls.log"


def profiles_toml(tmp_path: Path, local_path: str | None) -> Path:
    text = (
        "[devxkit.workers]\nschema_version = 1\n\n"
        f'[[devxkit.workers.profiles]]\nname = "lab"\ntransport = "ssh"\n'
        f'host = "{HOST}"\npath = "{SSH_PATH}"\nrepo = "{REPO}"\n'
    )
    if local_path:
        text += (
            f'\n[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\n'
            f'path = "{local_path}"\nrepo = "{REPO}"\n'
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
    git(root, "remote", "add", "origin", ORIGIN)  # a plain config entry; never fetched
    git(root, "add", ".project.toml")
    git(root, "commit", "-q", "-m", "init")
    return root.resolve(), git(root, "rev-parse", "HEAD")


def ci_receipt(expected_head: str, *, result: str = "pass", **overrides: object) -> dict:
    """A complete, valid ``devxkit ci run --json`` receipt; overrides mutate it."""
    code = 0 if result == "pass" else 1
    receipt: dict = {
        "schema_version": 1,
        "generator": "devxkit ci",
        "kind": "local_ci_run",
        "run_id": "20260101T000000Z-abcdef123456-a1b2c3",
        "state": "complete",
        "result": result,
        "worktree": SSH_PATH,
        "expected_head": expected_head,
        "head": expected_head,
        "tree": TREE,
        "final_head": expected_head,
        "final_tree": TREE,
        "config_sha256": CONFIG_SHA,
        "duration_seconds": 1.5,
        "evidence_dir": "/home/u/.local/state/devxkit/ci/key/20260101T000000Z-abcdef123456-a1b2c3",
        "steps": [
            {
                "index": 1,
                "command": "true",
                "status": result,
                "exit_code": code,
                "log": {"file": "step-01.log", "bytes": 0, "sha256": "d" * 64},
            }
        ],
    }
    return receipt | overrides


def ci_pass_json(expected_head: str, *, result: str = "pass", **overrides: object) -> str:
    return json.dumps(ci_receipt(expected_head, result=result, **overrides))


def ci_status_json(
    found: bool,
    *,
    result: str = "pass",
    matches: bool = True,
    head: str = SHA_A,
    **overrides: object,
) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "generator": "devxkit ci status",
            "kind": "local_ci_status",
            "found": found,
            "matches_current_head": matches if found else None,
            "current_head": head,
            "current_dirty": False,
            "problem": None if found else "no local CI evidence",
            "evidence": ci_receipt(head, result=result, **overrides) if found else None,
        }
    )


ROUTE_CLEAR = json.dumps(
    {
        "worktree": {"path": SSH_PATH},
        "problem": None,
        "agent_processes_in_worktree": [],
        "reservation": None,
    }
)


def setup_ssh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **fake_env: str) -> Path:
    bin_dir, log = fake_bin(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    monkeypatch.setenv("FAKE_ROUTE_JSON", ROUTE_CLEAR)
    for key, value in fake_env.items():
        monkeypatch.setenv(f"FAKE_{key}", value)
    return log


def run_ssh_confirmed(tmp_path: Path, *extra: str) -> tuple[dict, int]:
    result = invoke(
        "run",
        "--profile",
        "lab",
        "--expected-head",
        SHA_A,
        "--confirm",
        *extra,
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    return out_json(result), result.exit_code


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
        f'host = "{HOST}"\npath = "{SSH_PATH}"\nrepo = "{REPO}"\n'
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
        if "repo =" not in profile:
            profile += 'repo = "a/b"\n'  # isolate the field under test
        text = "[devxkit.workers]\nschema_version = 1\n\n[[devxkit.workers.profiles]]\n" + profile
        with pytest.raises(WorkersPolicyError, match=needle):
            parse_policy(loads(text))

    ok_ssh = (
        f'name = "lab"\ntransport = "ssh"\nhost = "{HOST}"\npath = "{SSH_PATH}"\nrepo = "{REPO}"\n'
    )
    for bad, needle in [
        # repo identity is mandatory, exact owner/repo, never a URL
        ('name = "lab"\ntransport = "local"\npath = "/srv/x"\nrepo = ""\n', "repo"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/x"\nrepo = "x"\n', "repo"),
        (
            'name = "lab"\ntransport = "local"\npath = "/srv/x"\nrepo = "https://github.com/a/b"\n',
            "repo",
        ),
        ('name = "lab"\ntransport = "local"\npath = "/srv/x"\nrepo = "a/b.git"\n', "repo"),
        ('name = "lab"\ntransport = "local"\npath = "/srv/x"\nrepo = "a/.."\n', "repo"),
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
            'repo = "Owner/Repo"\n'
        )
    )
    assert dotted.by_name("dots").path == "/home/u/.agent-runs/repo"
    assert dotted.by_name("dots").repo == "owner/repo"  # canonical, case-insensitive


def test_malformed_devxkit_table_and_boolean_schema_are_typed_refusals() -> None:
    from tomllib import loads

    profile = (
        '[[devxkit.workers.profiles]]\nname = "lab"\ntransport = "local"\n'
        f'path = "/srv/x"\nrepo = "{REPO}"\n'
    )
    for text, needle in [
        ('devxkit = "not-a-table"\n', r"\[devxkit\] must be a table"),
        ("devxkit = 3\n", r"\[devxkit\] must be a table"),
        ("[devxkit]\nworkers = 1\n", "missing"),
        ("[devxkit.workers]\nschema_version = true\n" + profile, "schema_version"),
        ("[devxkit.workers]\nschema_version = 1.0\n" + profile, "schema_version"),
    ]:
        with pytest.raises(WorkersPolicyError, match=needle):
            parse_policy(loads(text))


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


def test_ssh_argv_forces_noninteractive_strict_and_no_forwarding() -> None:
    argv = transport.ssh_argv(HOST, "git rev-parse HEAD")
    forced = [argv[i + 1] for i, token in enumerate(argv) if token == "-o"]
    assert tuple(forced) == FORCED_SSH_OPTIONS
    # BatchMode (no password prompt), strict host keys (no bypass) and every
    # forwarding path explicitly off, even if ssh config would enable one.
    assert argv[0] == "ssh" and argv[-3:] == ["--", HOST, "git rev-parse HEAD"]
    assert not {"-A", "-X", "-Y", "-L", "-R", "-D", "-W"} & set(argv)
    assert "StrictHostKeyChecking=no" not in argv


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
    # identity is the normalized owner/repo compared with the *declared* repo;
    # the raw origin URL is never reported.
    assert checkout["origin_repo"] == REPO and checkout["repo_matches"] is True
    assert "origin_url" not in checkout and ORIGIN not in result.stdout
    assert checkout["tree"] == TREE
    assert checkout["dirty"] is False
    calls = log.read_text().splitlines()
    assert len(calls) == 7  # the fixed closed probe set, nothing else
    for call in calls:
        for option in FORCED_SSH_OPTIONS:
            assert option in call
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
    assert any("output_exceeded_cap: status" in r for r in payload["checkout"]["reasons"])


def test_status_reports_detached_dirty_without_raw_file_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        SSH_DETACHED="1",
        STATUS=" M secret-customer-list.txt\\n?? other.txt\\n",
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
    assert checkout["dirty"] is True and checkout["dirty_count"] == 2
    # Untrusted dirty file names are counted, never echoed.
    assert "dirty_entries" not in checkout
    assert "secret-customer-list" not in result.stdout and "other.txt" not in result.stdout


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"SSH_NO_ORIGIN": "1"}, "origin_unknown"),
        ({"ORIGIN_URL": "https://gitlab.com/jesuserro/devxkit.git"}, "origin_unsupported"),
        (
            {"ORIGIN_URL": "https://ci-bot:ghp_SECRETTOKEN@github.com/jesuserro/devxkit.git"},
            "origin_unsupported",
        ),
        ({"ORIGIN_URL": "git@github.com:someone-else/other.git"}, "repo_identity_mismatch"),
    ],
)
def test_status_origin_unknown_unsupported_or_different_is_unverified_and_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str], reason: str
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, STATUS="", **env)
    result = invoke(
        "status", "--profile", "lab", "--profiles", str(profiles_toml(tmp_path, None)), "--json"
    )
    assert result.exit_code == 1
    checkout = out_json(result)["checkout"]
    assert checkout["verdict"] in {"unreadable", "mismatch"}
    assert any(reason in r for r in checkout["reasons"])
    # Credentials embedded in an origin URL never reach any report.
    assert "SECRETTOKEN" not in result.stdout and "ci-bot" not in result.stdout


def test_origin_slug_is_canonical_and_strict() -> None:
    slug = probe_mod.origin_slug
    for url in (
        "git@github.com:JesusErro/DevXKit.git",
        "https://github.com/jesuserro/devxkit",
        "https://github.com/jesuserro/devxkit.git/",
        "ssh://git@github.com/jesuserro/devxkit.git",
    ):
        assert slug(url) == REPO, url
    for url in (
        "",
        "https://user:tok@github.com/jesuserro/devxkit.git",
        "https://github.com/jesuserro/devxkit/extra",
        "http://github.com/jesuserro/devxkit",
        "git@gitlab.com:jesuserro/devxkit.git",
        "/srv/mirror/devxkit.git",
        "git@github.com:jesuserro/devxkit.git; id",
    ):
        assert slug(url) is None, url


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"HEAD": "not-a-sha"}, "head_malformed"),
        ({"TREE": "short"}, "tree_malformed"),
        ({"ROOT": "relative/path"}, "checkout_root_mismatch"),
        ({"STATUS": "garbage-line\\n"}, "status_malformed"),
        ({"HEAD": SHA_A + "\\n" + SHA_B}, "head_malformed"),
    ],
)
def test_status_incomplete_or_malformed_identity_is_never_verified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str], reason: str
) -> None:
    env = {"HEAD": SHA_A, "STATUS": ""} | env
    setup_ssh(monkeypatch, tmp_path, **env)
    result = invoke(
        "status", "--profile", "lab", "--profiles", str(profiles_toml(tmp_path, None)), "--json"
    )
    assert result.exit_code == 1
    checkout = out_json(result)["checkout"]
    assert checkout["verdict"] != "verified"
    assert any(reason in r for r in checkout["reasons"])


def test_status_common_dir_must_be_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, STATUS="", COMMON="relative/.git")
    result = invoke(
        "status", "--profile", "lab", "--profiles", str(profiles_toml(tmp_path, None)), "--json"
    )
    assert result.exit_code == 1
    checkout = out_json(result)["checkout"]
    assert checkout["verdict"] == "unreadable"
    assert any("common_dir_malformed" in r for r in checkout["reasons"])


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
    assert checkout["origin_repo"] == REPO and checkout["repo_matches"] is True
    assert checkout["tree"] == git(root, "rev-parse", "HEAD^{tree}")


def test_status_local_root_mismatch_and_missing_checkout(tmp_path: Path) -> None:
    root, _head = ci_fixture(tmp_path)
    # A subdirectory of the real root is not the declared checkout root.
    sub = root / "sub"
    sub.mkdir()
    profiles = tmp_path / "bad.toml"
    profiles.write_text(
        "[devxkit.workers]\nschema_version = 1\n\n"
        f'[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\n'
        f'path = "{sub}"\nrepo = "{REPO}"\n'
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
        f'[[devxkit.workers.profiles]]\nname = "home"\ntransport = "local"\n'
        f'path = "{gone}"\nrepo = "{REPO}"\n'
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
    assert payload["basis"] == "validated_ci_receipt"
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
    assert payload["basis"] == "validated_ci_receipt"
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
    # CI says "pass" but its final HEAD moved: contradicted evidence is FAILED.
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A, final_head=SHA_B))
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 1
    assert payload["outcome"] == "failed"
    assert any("ci_final_head_differs" in r for r in payload["reasons"])


def test_run_ssh_receipt_for_another_head_is_unknown_never_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_B))
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 3 and payload["outcome"] == "unknown"
    assert any("differs_from_requested_head" in r for r in payload["reasons"])


def _drift_profile() -> object:
    return parse_policy(
        {
            "devxkit": {
                "workers": {
                    "schema_version": 1,
                    "profiles": [
                        {
                            "name": "lab",
                            "transport": "ssh",
                            "host": HOST,
                            "path": SSH_PATH,
                            "repo": REPO,
                        }
                    ],
                }
            }
        }
    ).by_name("lab")


def _scripted_probe(*checkouts: dict):
    """Probe stub returning each scripted checkout in order (pre-run, post-run)."""
    queue = list(checkouts)

    def fake_probe(_profile, _timeout, **_kwargs):
        checkout = {
            "verdict": "verified",
            "reasons": [],
            "head": SHA_A,
            "tree": TREE,
            "dirty": False,
            "root": SSH_PATH,
            "declared_path": SSH_PATH,
        } | queue.pop(0)
        return {
            "schema_version": 1,
            "probe": {
                "verdict": "reachable",
                "reasons": [],
                "duration_seconds": 0.1,
                "output_truncated": False,
            },
            "checkout": checkout,
        }

    return fake_probe


@pytest.mark.parametrize(
    ("after", "outcome"),
    [
        ({"head": SHA_B}, "post_run_drift"),
        ({"tree": "f" * 40}, "post_run_drift"),
        ({"dirty": True}, "post_run_drift"),
        ({"verdict": "unreadable", "reasons": ["status_unreadable"]}, "post_run_drift"),
    ],
)
def test_run_pass_requires_a_verified_clean_unchanged_checkout_afterwards(
    monkeypatch: pytest.MonkeyPatch, after: dict, outcome: str
) -> None:
    """A valid PASS receipt whose checkout then moves/dirties is drift, never PASS."""
    monkeypatch.setattr(runner.probe_mod, "probe", _scripted_probe({}, after))
    monkeypatch.setattr(
        runner, "ownership_guard", lambda *_a, **_k: {"state": "clear", "reasons": []}
    )
    monkeypatch.setattr(
        runner.transport,
        "run_ssh",
        lambda *_a, **_k: transport.TransportResult(
            0, ci_pass_json(SHA_A).encode(), False, False, 0.1, None
        ),
    )
    payload = runner.run(_drift_profile(), SHA_A, confirm=True, timeout=30)
    assert payload["outcome"] == outcome
    assert payload["outcome"] != "pass"


def test_run_pass_with_transport_lost_after_the_run_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pre = _scripted_probe({})
    calls = {"n": 0}

    def flaky(profile, timeout, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return pre(profile, timeout)
        return {
            "probe": {"verdict": "transport_error", "reasons": ["gone"], "output_truncated": False},
            "checkout": None,
        }

    monkeypatch.setattr(runner.probe_mod, "probe", flaky)
    monkeypatch.setattr(
        runner, "ownership_guard", lambda *_a, **_k: {"state": "clear", "reasons": []}
    )
    monkeypatch.setattr(
        runner.transport,
        "run_ssh",
        lambda *_a, **_k: transport.TransportResult(
            0, ci_pass_json(SHA_A).encode(), False, False, 0.1, None
        ),
    )
    payload = runner.run(_drift_profile(), SHA_A, confirm=True, timeout=30)
    assert payload["outcome"] == "unknown"
    assert any("post_run_state_unverified" in r for r in payload["reasons"])


# ------------------------------------- run: receipt validation (review)


def test_synthetic_minimal_receipt_is_unknown_never_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Reproduced false PASS: only state/result/final_head, nothing was executed."""
    synthetic = json.dumps({"state": "complete", "result": "pass", "final_head": SHA_A})
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=synthetic)
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "unknown"
    assert code == 3
    assert "basis" not in payload or payload["outcome"] != "pass"
    assert "CI PASS" not in json.dumps(payload)


def _mutations() -> list[tuple[str, dict]]:
    good = ci_receipt(SHA_A)
    drop = lambda key: {k: v for k, v in good.items() if k != key}  # noqa: E731
    return [
        ("no_kind", drop("kind")),
        ("wrong_kind", good | {"kind": "local_ci_plan"}),
        ("bool_schema", good | {"schema_version": True}),
        ("schema_2", good | {"schema_version": 2}),
        ("state_running", good | {"state": "running"}),
        ("no_head", drop("head")),
        ("other_head", good | {"head": SHA_B}),
        ("no_expected", drop("expected_head")),
        ("no_tree", drop("tree")),
        ("no_final_tree", drop("final_tree")),
        ("no_final_head", drop("final_head")),
        ("bad_config_hash", good | {"config_sha256": "zz"}),
        ("no_config_hash", drop("config_sha256")),
        ("other_worktree", good | {"worktree": "/srv/elsewhere"}),
        ("bad_run_id", good | {"run_id": "x; rm -rf /"}),
        ("no_steps", good | {"steps": []}),
        ("steps_not_list", good | {"steps": "pass"}),
        ("step_index_gap", good | {"steps": [dict(good["steps"][0], index=2)]}),
        ("step_exit_bool", good | {"steps": [dict(good["steps"][0], exit_code=False)]}),
        ("step_exit_none", good | {"steps": [dict(good["steps"][0], exit_code=None)]}),
        ("step_no_log", good | {"steps": [dict(good["steps"][0], log=None)]}),
        ("step_bad_digest", good | {"steps": [dict(good["steps"][0], log={"sha256": "x"})]}),
        (
            "too_many_steps",
            good | {"steps": [dict(good["steps"][0], index=i) for i in range(1, 66)]},
        ),
        ("mode_selective", good | {"mode": "selective"}),
        ("mode_unrecognized", good | {"mode": "turbo"}),
        ("mode_bool", good | {"mode": True}),
    ]


@pytest.mark.parametrize(
    ("label", "receipt"), _mutations(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_incomplete_or_inconsistent_receipts_are_never_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, label: str, receipt: dict
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=json.dumps(receipt))
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] != "pass", label
    assert code != 0, label


def test_step_failures_and_tree_drift_are_failed_not_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good = ci_receipt(SHA_A)
    for receipt in (
        good | {"steps": [dict(good["steps"][0], status="fail", exit_code=1)]},
        good | {"steps": [dict(good["steps"][0], status="skipped", exit_code=None)]},
        good | {"steps": [dict(good["steps"][0], exit_code=3)]},
        good | {"final_tree": "f" * 40},
        good | {"tree": "f" * 40},  # not the independently probed tree
    ):
        setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=json.dumps(receipt))
        payload, code = run_ssh_confirmed(tmp_path)
        assert payload["outcome"] == "failed" and code == 1, receipt


def test_selective_receipt_is_unknown_never_pass_or_fail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A selective receipt proves a subset ran; it proves nothing about the full gate."""
    receipt = ci_receipt(SHA_A) | {
        "mode": "selective",
        "selection": {"requested": True, "decision": "selective"},
    }
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=json.dumps(receipt))
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "unknown" and code == 3
    assert "ci_selective_receipt_is_not_full_gate" in payload["reasons"]
    assert payload["ci"]["mode"] == "selective"


@pytest.mark.parametrize("cleanup", ["verified", "unknown"])
def test_parallel_receipt_is_unknown_for_fixed_sequential_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cleanup: str
) -> None:
    receipt = ci_receipt(
        SHA_A, observation={"version": 2, "execution": "parallel", "cleanup": cleanup}
    )
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=json.dumps(receipt))
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "unknown" and code == 3
    assert "ci_parallel_receipt_is_not_fixed_worker_execution" in payload["reasons"]


def test_legacy_receipt_without_mode_stays_a_valid_full_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    receipt = ci_receipt(SHA_A)
    assert "mode" not in receipt  # pre-v1.10 evidence
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A))
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "pass" and code == 0
    assert payload["ci"]["mode"] is None


def test_a_valid_pass_receipt_with_nonzero_transport_exit_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A), CI_EXIT="7")
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "unknown" and code == 3
    assert any("transport_exit_not_zero" in r for r in payload["reasons"])


def test_run_receipt_report_is_a_sanitized_whitelist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    receipt = ci_receipt(
        SHA_A,
        evidence_dir="/tmp/$(touch pwned)",
        injected_field="TOKEN=abc",
        steps=[
            {
                "index": 1,
                "command": "echo super-secret-command",
                "reason": "raw text",
                "status": "pass",
                "exit_code": 0,
                "log": {"file": "../../etc/passwd", "bytes": 3, "sha256": "d" * 64},
            }
        ],
    )
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=json.dumps(receipt))
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "pass" and code == 0
    dumped = json.dumps(payload)
    assert "super-secret-command" not in dumped and "TOKEN=abc" not in dumped
    assert "touch pwned" not in dumped and "etc/passwd" not in dumped
    assert payload["ci"]["evidence_dir"] is None
    assert payload["ci"]["steps"][0]["log"] == {"bytes": 3, "sha256": "d" * 64}


def test_ci_refusal_reasons_are_bounded_and_printable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = json.dumps({"result": "refused", "reasons": ["dirty_worktree: " + "x" * 500] * 40})
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=refused)
    payload, code = run_ssh_confirmed(tmp_path)
    assert payload["outcome"] == "refused" and code == 1
    assert len(payload["reasons"]) <= runner.MAX_REASONS
    assert all(len(r) <= runner.MAX_REASON_CHARS for r in payload["reasons"])
    # control characters from an untrusted receipt are neutralized
    assert runner._clean_reasons(["bad\x1b[31mred"]) == ["bad?[31mred"]


# ------------------------------------ run: timeouts / unknown outcomes


def test_timeout_after_launch_reports_unknown_execution_not_executed_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_HANG="1")
    payload, code = run_ssh_confirmed(tmp_path, "--timeout", "2")
    assert code == 3 and payload["outcome"] == "timeout"
    assert payload["executed"] is None  # never the false claim "not executed"
    assert payload["execution_outcome"] == "unknown"
    assert any("cannot promise a remote kill" in r for r in payload["reasons"])


def test_disconnect_after_launch_reports_unknown_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_FAIL="1")
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 3 and payload["outcome"] == "transport_error"
    assert payload["executed"] is None and payload["execution_outcome"] == "unknown"


def test_run_bounded_enforces_the_declared_timeout_without_extension() -> None:
    result = transport.run_bounded(["sleep", "30"], cwd=None, timeout=0.5)
    assert result.timed_out is True
    assert result.duration_seconds < 5  # declared bound + process-group teardown only


def test_child_environment_drops_git_overrides_and_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
    ):
        monkeypatch.setenv(name, "/nonexistent")
    monkeypatch.setenv("MY_API_TOKEN", "t")
    env = transport._scrubbed_env()
    assert not [k for k in env if k.startswith("GIT_") and k != "GIT_OPTIONAL_LOCKS"]
    assert "MY_API_TOKEN" not in env


def test_transport_env_drops_connection_string_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #40: the worker transport reuses the CI connection-string rule."""
    dropped = (
        "DATABASE_URL",
        "SENTRY_DSN",
        "REDIS_URL",
        "CELERY_BROKER_URL",
        "AZURE_STORAGE_CONNECTION_STRING",
        "MONGODB_URI",
    )
    for name in dropped:
        monkeypatch.setenv(name, "fixture-value")
    monkeypatch.setenv("HOMEPAGE_URL", "https://example.invalid")
    env = transport._scrubbed_env()
    assert all(name not in env for name in dropped)
    assert env["HOMEPAGE_URL"] == "https://example.invalid"


def test_status_local_ignores_inherited_git_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, head = ci_fixture(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / "index"))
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
    assert out_json(result)["checkout"]["head"] == head


# ------------------------------------------------ run: repository identity


def test_run_refuses_when_origin_differs_from_the_declared_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        ORIGIN_URL="git@github.com:someone-else/other.git",
        CI_RUN_JSON=ci_pass_json(SHA_A),
    )
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 1 and payload["executed"] is False
    assert any("repo_identity_mismatch" in r for r in payload["refused"])
    assert not any("devxkit ci run" in c for c in log.read_text().splitlines())


def test_run_refuses_unknown_origin_and_never_uses_the_callers_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(
        monkeypatch, tmp_path, HEAD=SHA_A, SSH_NO_ORIGIN="1", CI_RUN_JSON=ci_pass_json(SHA_A)
    )
    monkeypatch.chdir(tmp_path)  # an arbitrary caller cwd must not matter
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 1 and payload["executed"] is False
    assert any("origin_unknown" in r for r in payload["refused"])
    assert not any("devxkit ci run" in c for c in log.read_text().splitlines())


def test_identity_is_verified_against_the_profile_even_from_another_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_RUN_JSON=ci_pass_json(SHA_A))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 0 and payload["outcome"] == "pass"


# ----------------------------------------------- run: ownership (guard)


@pytest.mark.parametrize(
    ("route", "outcome_code", "needle"),
    [
        (
            {"agent_processes_in_worktree": [{"pid": 7}]},
            1,
            "agent_process_in_worktree",
        ),
        (
            {"reservation": {"worker": "w"}, "owner_process": {"verdict": "present"}},
            1,
            "worktree_reserved",
        ),
        (
            {"reservation": {"worker": "w"}, "owner_process": {"verdict": "unknown"}},
            3,
            "ownership_unknown",
        ),
        ({"reservation": {"worker": "w"}}, 3, "ownership_unknown"),
        ({"problem": ["reservation_malformed"]}, 3, "ownership_unknown"),
        ({"agent_processes_in_worktree": None}, 3, "ownership_unknown"),
        ({"worktree": {"path": "/srv/elsewhere"}}, 3, "ownership_unknown"),
    ],
)
def test_run_fails_closed_for_active_or_unknown_ownership(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    route: dict,
    outcome_code: int,
    needle: str,
) -> None:
    log = setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        CI_RUN_JSON=ci_pass_json(SHA_A),
        ROUTE_JSON=json.dumps(json.loads(ROUTE_CLEAR) | route),
    )
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == outcome_code, payload
    assert payload["executed"] is False
    assert needle in json.dumps(payload["refused"] if code == 1 else payload["reasons"])
    assert not any("devxkit ci run" in c for c in log.read_text().splitlines())
    # the guard is observation only: no claim/handoff/signal command was ever sent
    assert not any(
        ("route claim" in c or "route handoff" in c or "kill" in c)
        for c in log.read_text().splitlines()
    )


def test_run_ownership_check_failure_is_unknown_not_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        CI_RUN_JSON=ci_pass_json(SHA_A),
        ROUTE_JSON="not json (old devxkit without route)",
    )
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 3 and payload["outcome"] == "unknown" and payload["executed"] is False


def test_a_stale_reservation_with_a_gone_owner_does_not_block_but_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    route = json.loads(ROUTE_CLEAR) | {
        "reservation": {"worker": "w"},
        "owner_process": {"verdict": "gone", "kind": "missing"},
    }
    setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        CI_RUN_JSON=ci_pass_json(SHA_A),
        ROUTE_JSON=json.dumps(route),
    )
    payload, code = run_ssh_confirmed(tmp_path)
    assert code == 0
    assert payload["ownership"]["reservation"] == "stale_owner_gone"  # never taken over


def test_run_local_unreadable_real_reservation_fails_closed(
    local_env: tuple[Path, str, Path], tmp_path: Path
) -> None:
    from devxkit.routing import reservation

    root, head, state = local_env
    key = reservation.worktree_identity(root)["key"]
    record_dir = reservation.default_state_base() / key
    record_dir.mkdir(parents=True)
    record = record_dir / "reservation.json"
    record.write_text("{not json")
    record.chmod(0o600)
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
    assert result.exit_code == 3, result.stdout + result.stderr
    payload = out_json(result)
    assert payload["executed"] is False and payload["outcome"] == "unknown"
    assert not (state / "devxkit" / "ci").exists()  # CI never started
    assert record.read_text() == "{not json"  # reservation untouched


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


def _evidence(monkeypatch, tmp_path, status_json, *extra):
    setup_ssh(monkeypatch, tmp_path, HEAD=SHA_A, CI_STATUS_JSON=status_json)
    result = invoke(
        "evidence",
        "--profile",
        "lab",
        *extra,
        "--profiles",
        str(profiles_toml(tmp_path, None)),
        "--json",
    )
    return out_json(result), result.exit_code


def test_evidence_synthetic_receipt_is_unknown_not_verified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = json.dumps(
        {
            "schema_version": 1,
            "kind": "local_ci_status",
            "found": True,
            "matches_current_head": True,
            "evidence": {"state": "complete", "result": "pass", "final_head": SHA_A},
        }
    )
    payload, code = _evidence(monkeypatch, tmp_path, status)
    assert code == 3 and payload["outcome"] == "unknown"
    assert payload.get("verified_pass_at_current_head") is not True


@pytest.mark.parametrize(
    "status",
    [
        ci_status_json(True, matches=False),
        json.dumps(json.loads(ci_status_json(True)) | {"current_dirty": True}),
        json.dumps(json.loads(ci_status_json(True)) | {"current_head": SHA_B}),
        ci_status_json(True, tree="f" * 40),
        ci_status_json(True, final_tree="f" * 40),
    ],
)
def test_evidence_not_matching_the_current_checkout_is_not_verified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str
) -> None:
    payload, code = _evidence(monkeypatch, tmp_path, status)
    assert payload["verified_pass_at_current_head"] is False
    assert code == 1


def test_evidence_run_id_must_match_and_output_is_sanitized(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    status = ci_status_json(
        True,
        steps=[
            {
                "index": 1,
                "command": "echo super-secret-command",
                "status": "pass",
                "exit_code": 0,
                "log": {"file": "step-01.log", "bytes": 1, "sha256": "d" * 64},
            }
        ],
        evidence_dir="/tmp/x y",
    )
    payload, code = _evidence(monkeypatch, tmp_path, status, "--run-id", "other-run")
    assert code == 1 and payload["verified_pass_at_current_head"] is False
    assert "super-secret-command" not in json.dumps(payload)
    assert payload["evidence"]["evidence_dir"] is None


def test_evidence_refuses_an_unverified_checkout_before_asking_for_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = setup_ssh(
        monkeypatch,
        tmp_path,
        HEAD=SHA_A,
        ORIGIN_URL="git@github.com:someone-else/other.git",
        CI_STATUS_JSON=ci_status_json(True),
    )
    result = invoke(
        "evidence", "--profile", "lab", "--profiles", str(profiles_toml(tmp_path, None)), "--json"
    )
    assert result.exit_code == 1 and out_json(result)["outcome"] == "refused"
    assert not any("devxkit ci status" in c for c in log.read_text().splitlines())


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
