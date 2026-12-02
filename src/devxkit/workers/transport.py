"""Bounded noninteractive transport for declared worker profiles.

Both transports run exactly one fixed argv command with no local shell:
``local`` is a direct subprocess in the checkout, ``ssh`` is the existing
system SSH client forced into ``BatchMode=yes`` (a password prompt can never
appear; an unauthenticated host fails instead) and strict noninteractive
host-key checking. No SSH options, aliases or commands are ever accepted from
the caller: the command string is a fixed template whose interpolated parts
are already policy-validated. Output is capped, every call has a bounded
timeout that terminates the whole process group, and the child environment is
scrubbed of credential-looking variables. A transport result reports what
happened; it never classifies a CI outcome — that distinction belongs to the
caller.
"""

from __future__ import annotations

import contextlib
import os
import re
import selectors
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from devxkit.ci.runner import _GIT_ENV_DROP, _terminate, credential_bearing_env_name

from .policy import declared_path_is_safe

MAX_OUTPUT_BYTES = 256 * 1024
DEFAULT_PROBE_TIMEOUT_SECONDS = 30.0
MAX_PROBE_TIMEOUT_SECONDS = 300.0
DEFAULT_RUN_TIMEOUT_SECONDS = 2400.0
MAX_RUN_TIMEOUT_SECONDS = 14400.0
SSH_TRANSPORT_EXIT = 255
# Forced on every connection and placed on the command line, which wins over
# any ``~/.ssh/config`` value for the same option: noninteractive, strict host
# keys, bounded connect, and *no* forwarding of any kind — a configured
# ForwardAgent/ForwardX11/port forward/LocalCommand can never ride along.
SSH_FORCED_OPTIONS = (
    "BatchMode=yes",
    "StrictHostKeyChecking=yes",
    "ConnectTimeout=10",
    "ForwardAgent=no",
    "ForwardX11=no",
    "ClearAllForwardings=yes",
    "PermitLocalCommand=no",
)
_READ_CHUNK = 65536

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
# Bounded run identifiers from the CI evidence contract.
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class TransportStartError(RuntimeError):
    """The transport executable itself could not start; nothing ran."""


@dataclass(frozen=True, slots=True)
class TransportResult:
    exit_code: int | None
    stdout: bytes
    truncated: bool
    timed_out: bool
    duration_seconds: float
    start_error: str | None


def _scrubbed_env() -> dict[str, str]:
    """Child environment: the CI runner's rules, plus every ``GIT_*`` override.

    Credential-looking names are dropped (same rule as the CI runner,
    including conventional credential-bearing connection-string names such as
    ``DATABASE_URL``/``*_DSN``), the CI runner's repository-override variables
    are dropped, and so is every other ``GIT_*`` variable (object/alternate/
    namespace/config overrides), so an inherited override can never redirect
    a probe or the CI run to a different repository than the declared
    checkout.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if not credential_bearing_env_name(k)
        and k not in _GIT_ENV_DROP
        and not k.startswith("GIT_")
    }
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    return env


def run_bounded(
    argv: list[str], *, cwd: Path | None, timeout: float, cap: int = MAX_OUTPUT_BYTES
) -> TransportResult:
    """Run one argv command with capped output and a hard group timeout."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(cwd) if cwd else None,
            env=_scrubbed_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as error:
        return TransportResult(
            exit_code=None,
            stdout=b"",
            truncated=False,
            timed_out=False,
            duration_seconds=round(time.monotonic() - started, 3),
            start_error=error.strerror or type(error).__name__,
        )
    collected = bytearray()
    truncated = False
    timed_out = False
    eof = False
    deadline = started + timeout
    stream = process.stdout
    if stream is None:  # unreachable with stdout=PIPE; fail closed
        _terminate(process)
        return TransportResult(
            exit_code=process.returncode,
            stdout=b"",
            truncated=False,
            timed_out=False,
            duration_seconds=round(time.monotonic() - started, 3),
            start_error="no stdout pipe",
        )
    selector = selectors.DefaultSelector()
    try:
        selector.register(stream, selectors.EVENT_READ)
        while not eof and not truncated and not timed_out:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            events = selector.select(min(remaining, 0.25))
            if not events:
                continue
            chunk = os.read(stream.fileno(), _READ_CHUNK)
            if not chunk:
                eof = True
                break
            collected += chunk
            if len(collected) > cap:
                del collected[cap:]
                truncated = True
                break
    finally:
        selector.close()
        with contextlib.suppress(OSError):
            stream.close()
    if truncated or timed_out:
        _terminate(process)
    else:
        try:
            # The declared deadline is never extended: a still-running child
            # at the deadline is a timeout, with no grace added.
            process.wait(timeout=max(deadline - time.monotonic(), 0.0))
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate(process)
    return TransportResult(
        exit_code=process.returncode,
        stdout=bytes(collected[:cap]),
        truncated=truncated,
        timed_out=timed_out,
        duration_seconds=round(time.monotonic() - started, 3),
        start_error=None,
    )


def local_command(path: str, git_args: list[str]) -> list[str]:
    """Fixed local git probe argv; the path is already policy-validated."""
    return ["git", "--no-optional-locks", "-C", path, *git_args]


def ssh_remote_command(path: str, git_args: list[str]) -> str:
    """Fixed remote git probe template.

    The remote string is built only from the fixed template and the
    policy-validated path, so no caller text can reach the remote shell.
    """
    return f"git --no-optional-locks -C {path} {' '.join(git_args)}"


def ssh_argv(host: str, remote_command: str) -> list[str]:
    """Noninteractive strict SSH argv with all forwarding forced off; no caller options."""
    argv = ["ssh"]
    for option in SSH_FORCED_OPTIONS:
        argv += ["-o", option]
    return [*argv, "--", host, remote_command]


def run_local(argv: list[str], *, cwd: Path | None, timeout: float) -> TransportResult:
    return run_bounded(argv, cwd=cwd, timeout=timeout)


def run_ssh(host: str, remote_command: str, *, timeout: float) -> TransportResult:
    """Run one fixed remote command. The outer bound always wins, even under ConnectTimeout."""
    return run_bounded(ssh_argv(host, remote_command), cwd=None, timeout=timeout)


def full_sha(value: str) -> bool:
    return bool(_FULL_SHA.fullmatch(value))


def valid_run_id(value: str) -> bool:
    return bool(_RUN_ID_RE.fullmatch(value))


def validate_template_path(path: str) -> str:
    """Re-validate the path at template-build time; the policy already bounds it.

    Defense in depth: even if a future bug let an unvalidated string reach a
    fixed command template, this re-check refuses it before any transport
    call, so interpolation can never carry shell syntax or traversal.
    """
    if not declared_path_is_safe(path):
        raise TransportStartError("refusing to interpolate an unvalidated checkout path")
    return path
