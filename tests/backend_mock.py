"""Shared subprocess mocks for devxkit dotfiles wrapper tests."""

from __future__ import annotations

import io
import subprocess
import sys
from typing import Any


def patch_make_backend(
    monkeypatch,
    *,
    stdout: str = "backend stdout sentinel\n",
    stderr: str = "backend stderr sentinel\n",
    returncode: int = 0,
    returncodes: list[int] | None = None,
) -> list[tuple[list[str], dict[str, Any]]]:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    call_index = {"value": 0}

    def resolve_returncode() -> int:
        if returncodes is None:
            return returncode
        index = min(call_index["value"], len(returncodes) - 1)
        return returncodes[index]

    def advance_sequence() -> None:
        if returncodes is not None:
            call_index["value"] += 1

    def combined_output() -> str:
        return f"{stdout}{stderr}"

    class FakePopenProcess:
        def __init__(self, argv: list[str], rc: int) -> None:
            self.args = argv
            self._returncode = rc
            self.stdout = io.StringIO(combined_output())

        def wait(self) -> int:
            rc = self._returncode
            advance_sequence()
            return rc

    def fake_popen(argv, **kwargs):
        rc = resolve_returncode()
        calls.append((list(argv), kwargs))
        return FakePopenProcess(list(argv), rc)

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        if kwargs.get("capture_output"):
            raise AssertionError(
                "summary mode must use bounded Popen capture, not subprocess.run capture_output"
            )
        rc = resolve_returncode()
        print(stdout, end="")
        print(stderr, end="", file=sys.stderr)
        advance_sequence()
        return subprocess.CompletedProcess(list(argv), rc)

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.Popen", fake_popen)
    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", fake_run)
    return calls


def is_summary_backend_call(kwargs: dict[str, Any]) -> bool:
    return kwargs.get("stdout") is subprocess.PIPE


def is_full_backend_call(kwargs: dict[str, Any]) -> bool:
    return not is_summary_backend_call(kwargs)
