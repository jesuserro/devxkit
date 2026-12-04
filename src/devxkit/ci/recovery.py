"""Private, bounded proof for same-worktree, same-revision CI recovery."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import sys
import tomllib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from devxkit.compat import product_config

from . import runner

PROOF_VERSION = 1
MAX_FILE = 64 << 20
MAX_RECEIPT = 4 << 20
RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}-[0-9a-f]{6}")


class ProofUnavailable(ValueError):
    """A missing proof or a resource outside the supported evidence model."""


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def read_file(
    path: Path, *, private: bool = False, single_link: bool = False, limit: int = MAX_FILE
) -> tuple[bytes, int]:
    """Read through real directories only, without blocking on special files."""
    with ExitStack() as stack:
        directory = os.open(path.anchor, os.O_DIRECTORY)
        stack.callback(os.close, directory)
        for part in path.parts[1:-1]:
            directory = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size > limit
                or (private and (before.st_uid != os.getuid() or before.st_mode & 0o077))
            ):
                raise ProofUnavailable("unsafe or oversized file")
            data = handle.read(limit + 1)
            after = os.fstat(fd)
            if (
                len(data) != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns
                or after.st_ctime_ns != before.st_ctime_ns
                or ((private or single_link) and after.st_nlink != 1)
            ):
                raise ProofUnavailable("file changed while reading or is hard-linked")
            return data, stat.S_IMODE(before.st_mode)


def _file_id(path: Path) -> str:
    data, mode = read_file(path)
    return digest([mode, hashlib.sha256(data).hexdigest()])


def _workspace_path(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(path.parts)
        and not path.is_absolute()
        and path.as_posix() == value
        and not {".git", ".."}.intersection(path.parts)
        and not any(ord(char) < 32 or char == "\\" for char in value)
    )


@dataclass(frozen=True)
class StepContract:
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    tools: tuple[str, ...]
    retry_safe: bool


@dataclass(frozen=True)
class Contract:
    steps: dict[int, StepContract]
    paths: tuple[str, ...]

    def files(self, root: Path) -> dict[str, str | None]:
        result: dict[str, str | None] = {}
        for path in self.paths:
            try:
                # Reject links and special files even for steps that would be rerun.
                data, mode = read_file(root / path, single_link=True)
            except FileNotFoundError:
                result[path] = None
                continue
            result[path] = digest([mode, hashlib.sha256(data).hexdigest()])
        return result

    def snapshot(
        self, ws: runner.Workspace, step: runner.PlannedStep, env: dict[str, str]
    ) -> dict[str, Any]:
        declaration = self.steps[step.index]
        executable = "/bin/sh" if step.mode == "shell" else shlex.split(step.command)[0]
        search = os.pathsep.join(
            str(ws.root / path) for path in env.get("PATH", os.defpath).split(os.pathsep)
        )
        tools = {}
        for tool in dict.fromkeys((*declaration.tools, executable, "git", sys.executable)):
            lookup = str(ws.root / tool) if "/" in tool and not Path(tool).is_absolute() else tool
            located = shutil.which(lookup, path=search)
            if located is None:
                raise ProofUnavailable("declared tool is unavailable")
            target = Path(located).resolve(strict=True)
            tools[tool] = [str(target), _file_id(target)]
        return {
            "files": self.files(ws.root),
            # Keep environment values and resolved tool paths out of the receipt.
            "runtime": digest(
                [
                    env,
                    tools,
                    sys.version,
                    tuple(platform.uname()),
                    _file_id(Path(__file__).resolve()),
                    _file_id(Path(runner.__file__).resolve()),
                ]
            ),
        }


def _strings(raw: dict[str, Any], key: str) -> tuple[str, ...]:
    values = raw.get(key)
    if (
        not isinstance(values, list)
        or len(values) > 64
        or any(not isinstance(value, str) or not value or len(value) > 512 for value in values)
        or len(set(values)) != len(values)
    ):
        raise ProofUnavailable(f"invalid recovery {key} declaration")
    return tuple(values)


def load_contract(ws: runner.Workspace) -> Contract | None:
    raw, _ = read_file(ws.root / ".project.toml", limit=MAX_RECEIPT)
    if hashlib.sha256(raw).hexdigest() != ws.config_sha256:
        raise ProofUnavailable("validation contract changed")
    table = product_config(tomllib.loads(raw.decode("utf-8")))
    agent = table.get("agent") if isinstance(table, dict) else None
    validation = agent.get("validation") if isinstance(agent, dict) else None
    config = validation.get("recovery") if isinstance(validation, dict) else None
    if config is None:
        return None
    if (
        not isinstance(config, dict)
        or set(config) != {"steps"}
        or not isinstance(config["steps"], list)
        or not config["steps"]
        or len(config["steps"]) > 64
    ):
        raise ProofUnavailable("invalid recovery contract")
    steps: dict[int, StepContract] = {}
    paths: set[str] = set()
    owners: dict[str, int] = {}
    for entry in config["steps"]:
        fields = {"index", "inputs", "outputs", "tools", "retry_safe"}
        if not isinstance(entry, dict) or set(entry) != fields:
            raise ProofUnavailable("invalid recovery step declaration")
        index = entry["index"]
        retry_safe = entry["retry_safe"]
        if (
            type(index) is not int
            or not 1 <= index <= len(ws.steps)
            or index in steps
            or type(retry_safe) is not bool
        ):
            raise ProofUnavailable("invalid or duplicate recovery step index")
        inputs, outputs, tools = (_strings(entry, key) for key in ("inputs", "outputs", "tools"))
        if any(not _workspace_path(path) for path in (*inputs, *outputs)):
            raise ProofUnavailable("unsafe declared workspace path")
        if any(path in owners for path in outputs):
            raise ProofUnavailable("output has multiple declared writers")
        owners.update(dict.fromkeys(outputs, index))
        steps[index] = StepContract(inputs, outputs, tools, retry_safe)
        paths.update((*inputs, *outputs))
    if len(paths) > 64:
        raise ProofUnavailable("too many declared recovery paths")
    if any(
        owners.get(path, index - 1) >= index
        for index, step in steps.items()
        for path in step.inputs
    ):
        raise ProofUnavailable("inputs must precede their readers and cannot be written in place")
    if any(not runner._git_ok(ws.root, "check-ignore", "-q", "--", f"./{path}") for path in owners):
        raise ProofUnavailable("outputs must be ignored, untracked paths")
    return Contract(steps, tuple(sorted(paths)))


def record_step(
    declaration: StepContract, before: dict, after: dict, passed: bool
) -> tuple[dict[str, Any] | None, str | None]:
    old, new = before["files"], after["files"]
    if before["runtime"] != after["runtime"]:
        return None, "tool, runtime or environment changed during step"
    if not passed:
        if declaration.retry_safe and old == new:
            return {"retry_safe": True}, None
        return None, "failed step has unknown cleanup or changed declared resources"
    if any(old[path] is None or old[path] != new[path] for path in declaration.inputs):
        return None, "declared input missing or changed during step"
    if any(new[path] is None for path in declaration.outputs):
        return None, "declared output missing"
    if any(old[path] != value for path, value in new.items() if path not in declaration.outputs):
        return None, "step changed another declared resource"
    return {
        "runtime": before["runtime"],
        "inputs": {path: old[path] for path in declaration.inputs},
        "outputs": {path: new[path] for path in declaration.outputs},
    }, None


@dataclass(frozen=True)
class RecoveryPlan:
    source: str
    receipt_sha256: str
    reused: tuple[dict, ...]
    reason: str

    def as_json(self, ws: runner.Workspace) -> dict[str, Any]:
        return {
            "source_run_id": self.source,
            "source_receipt_sha256": self.receipt_sha256,
            "reuse": [step["index"] for step in self.reused],
            "execute": [step.index for step in ws.steps[len(self.reused) :]],
            "reason": self.reason,
        }


def check_index(ws: runner.Workspace) -> None:
    entries = runner._git(ws.root, "ls-files", "-v", "-z").split("\0")
    if any(entry and not entry.startswith("H ") for entry in entries):
        raise ProofUnavailable("index hides tracked changes or has unmerged entries")
    if runner._drift(ws) or runner._git(
        ws.root,
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.ignoreStat=false",
        "-c",
        "core.fileMode=true",
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise ProofUnavailable("worktree identity drift")


def plan(
    ws: runner.Workspace,
    evidence_base: Path | None,
    source: str,
    env: dict[str, str],
    *,
    active_run: str | None = None,
) -> RecoveryPlan:
    """Verify an original completed failed run and its reusable ordered prefix."""
    try:
        if ws.blockers:
            raise runner.CiRefusal(list(ws.blockers))
        if not RUN_ID.fullmatch(source):
            raise ProofUnavailable("invalid source run ID")
        directory = (evidence_base or runner.default_evidence_base()).expanduser().absolute()
        if ws.root == directory.resolve() or ws.root in directory.resolve().parents:
            raise ProofUnavailable("evidence must be outside the worktree")
        repo_dir = directory / runner.repo_key(ws.root)
        run_dir = repo_dir / source
        for private_dir in (directory, repo_dir, run_dir):
            runner._require_private(private_dir)
        raw, _ = read_file(run_dir / "result.json", private=True, limit=MAX_RECEIPT)
        receipt_sha = hashlib.sha256(raw).hexdigest()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ProofUnavailable("malformed source receipt")
        if payload.get("state") != "complete" or payload.get("result") in ("timeout", "drift"):
            raise ProofUnavailable("source is interrupted, timed out or drifted")
        if payload.get("mode") != "full" or payload.get("kind") != "local_ci_run":
            raise ProofUnavailable("source is not a single full run")
        if payload.get("proof_version") != PROOF_VERSION:
            raise ProofUnavailable("source lacks current recovery proof")
        seal, _ = read_file(run_dir / "recovery-seal.json", private=True, limit=128)
        if json.loads(seal) != {"sha256": receipt_sha}:
            raise ProofUnavailable("source receipt hash mismatch")
        expected = {
            "schema_version": runner.CI_SCHEMA_VERSION,
            "kind": "local_ci_run",
            "mode": "full",
            "state": "complete",
            "result": "fail",
            "proof_version": PROOF_VERSION,
            "run_id": source,
            "worktree": str(ws.root),
            "evidence_dir": str(run_dir),
            "branch": ws.branch,
            "head": ws.head,
            "expected_head": ws.head,
            "final_head": ws.head,
            "tree": ws.tree,
            "final_tree": ws.tree,
            "config_sha256": ws.config_sha256,
        }
        if (
            type(payload.get("schema_version")) is not int
            or type(payload.get("proof_version")) is not int
            or any(payload.get(k) != v for k, v in expected.items())
        ):
            raise ProofUnavailable(
                "source is not an exact completed full failure with recovery proof"
            )
        contract = load_contract(ws)
        if contract is None:
            raise ProofUnavailable("recovery is undeclared")
        check_index(ws)
        contract.files(ws.root)
        steps = payload.get("steps")
        if not isinstance(steps, list) or len(steps) != len(ws.steps):
            raise ProofUnavailable("source step list does not match the contract")
        failed = False
        for entry, step in zip(steps, ws.steps, strict=True):
            if not isinstance(entry, dict) or (
                entry.get("index"),
                entry.get("command"),
                entry.get("mode"),
            ) != (step.index, step.command, step.mode):
                raise ProofUnavailable("source command identity mismatch")
            status = entry.get("status")
            code = entry.get("exit_code")
            if failed:
                if status != "not_run" or code is not None or entry.get("log") is not None:
                    raise ProofUnavailable("unexpected execution after source failure")
                continue
            if type(code) is not int or (status, code == 0) not in (
                ("pass", True),
                ("fail", False),
            ):
                raise ProofUnavailable("source step has ambiguous completion")
            log_path = run_dir / f"step-{step.index:02d}.log"
            data, _ = read_file(log_path, private=True)
            log = {
                "file": log_path.name,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            if entry.get("log") != log:
                raise ProofUnavailable(f"source log integrity check failed for step {step.index}")
            if status == "fail":
                failed = True
                declaration = contract.steps.get(step.index)
                if (
                    code < 0
                    or declaration is None
                    or not declaration.retry_safe
                    or entry.get("proof") != {"retry_safe": True}
                ):
                    raise ProofUnavailable(f"source step {step.index} has ambiguous cleanup")
        if not failed:
            raise ProofUnavailable("source failure is missing")
        _check_newer_runs(ws, run_dir, active_run)
        return _prefix(ws, contract, source, receipt_sha, steps, env)
    except (OSError, ValueError, RecursionError) as error:
        detail = (
            str(error)
            if isinstance(error, ProofUnavailable)
            else "missing or unreadable recovery proof"
        )
        raise runner.CiRefusal([f"recovery_unavailable: {detail}"]) from error


def _check_newer_runs(ws: runner.Workspace, source: Path, active_run: str | None) -> None:
    """An earlier good proof cannot establish cleanup after an ambiguous later run."""
    source_time = source.stat().st_mtime_ns
    count = 0
    for candidate in source.parent.iterdir():
        if candidate.name in (source.name, active_run) or not RUN_ID.fullmatch(candidate.name):
            continue
        info = candidate.lstat()
        if info.st_mtime_ns < source_time:
            continue
        count += 1
        if count > 64:
            raise ProofUnavailable("too many runs after the source receipt")
        runner._require_private(candidate)
        raw, _ = read_file(candidate / "result.json", private=True, limit=MAX_RECEIPT)
        payload = json.loads(raw)
        if (
            isinstance(payload, dict)
            and payload.get("schema_version") == runner.CI_SCHEMA_VERSION
            and payload.get("run_id") == candidate.name
            and payload.get("worktree") == str(ws.root)
            and payload.get("state") == "complete"
            and payload.get("head") == payload.get("final_head") == payload.get("expected_head")
            and payload.get("tree") == payload.get("final_tree")
            and isinstance(payload.get("steps"), list)
            and payload["steps"]
            and all(isinstance(step, dict) for step in payload["steps"])
        ):
            steps = payload["steps"]
            if (
                payload.get("kind") == "local_ci_run"
                and payload.get("result") == "pass"
                and all(step.get("status") in ("pass", "skipped") for step in steps)
            ) or (
                payload.get("kind") == runner.CI_COMPOSITE_KIND
                and payload.get("result") == "covered"
                and all(step.get("status") in ("pass", "reused") for step in steps)
            ):
                continue
            if payload.get("result") == "fail":
                failures = [
                    step
                    for step in payload["steps"]
                    if isinstance(step, dict) and step.get("status") == "fail"
                ]
                if len(failures) == 1 and failures[0].get("proof") == {"retry_safe": True}:
                    continue
        raise ProofUnavailable("a later run has ambiguous completion or cleanup")


def _prefix(
    ws: runner.Workspace,
    contract: Contract,
    source: str,
    receipt_sha: str,
    steps: list[dict],
    env: dict[str, str],
) -> RecoveryPlan:
    reused: list[dict] = []
    for step, entry in zip(ws.steps, steps, strict=True):
        if entry["status"] != "pass":
            reason = f"step {step.index} did not pass in source"
            break
        declaration = contract.steps.get(step.index)
        if declaration is None:
            reason = f"step {step.index} has no declared proof"
            break
        try:
            now = contract.snapshot(ws, step, env)
            proof, _ = record_step(declaration, now, now, True)
        except (OSError, ValueError):
            proof = None
        recorded = entry.get("proof")
        if proof is None or not isinstance(recorded, dict):
            reason = f"step {step.index} proof unavailable for a declared file or tool"
            break
        if proof != recorded:
            changed = next(
                (
                    label
                    for field, label in (
                        ("inputs", "declared inputs"),
                        ("outputs", "declared outputs"),
                        ("runtime", "tools, runtime or environment"),
                    )
                    if proof[field] != recorded.get(field)
                ),
                "proof format",
            )
            reason = f"step {step.index} proof differs for {changed}"
            break
        reused.append(entry)
    else:
        raise ProofUnavailable("source has no failed step")
    return RecoveryPlan(source, receipt_sha, tuple(reused), reason)
