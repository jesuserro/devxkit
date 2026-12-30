"""Private, bounded proof for same-worktree CI recovery."""

from __future__ import annotations

import contextlib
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
    metadata_independent: bool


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
        if not isinstance(entry, dict) or not fields <= entry.keys() <= fields | {
            "metadata_independent"
        }:
            raise ProofUnavailable("invalid recovery step declaration")
        index = entry["index"]
        retry_safe = entry["retry_safe"]
        metadata_independent = entry.get("metadata_independent", False)
        if (
            type(index) is not int
            or not 1 <= index <= len(ws.steps)
            or index in steps
            or type(retry_safe) is not bool
            or type(metadata_independent) is not bool
        ):
            raise ProofUnavailable("invalid or duplicate recovery step index")
        inputs, outputs, tools = (_strings(entry, key) for key in ("inputs", "outputs", "tools"))
        if any(not _workspace_path(path) for path in (*inputs, *outputs)):
            raise ProofUnavailable("unsafe declared workspace path")
        if any(path in owners for path in outputs):
            raise ProofUnavailable("output has multiple declared writers")
        owners.update(dict.fromkeys(outputs, index))
        steps[index] = StepContract(inputs, outputs, tools, retry_safe, metadata_independent)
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


UNDECLARED_REASON = (
    "no recovery contract is declared; sequential receipts lack current recovery proof"
)
PARALLEL_REASON = "parallel receipts cannot supply recovery proof"
DECLARED_REASON = "recovery contract is declared; sequential full runs can record exact-step proof"
UNVERIFIED_REASON = "recovery contract could not be verified; no recovery proof is claimed"


def capability(
    ws: runner.Workspace, *, parallel: bool = False, selective: bool = False
) -> dict[str, Any]:
    """Describe recovery visibility without recording or claiming proof."""
    declared = False
    status = "undeclared"
    reason = UNDECLARED_REASON
    execution = "parallel" if parallel else "sequential"
    if ws.config_sha256 is None or not ws.steps:
        status = "unverified"
        reason = UNVERIFIED_REASON
    else:
        try:
            contract = load_contract(ws)
        except (OSError, ValueError, runner.CiRefusal):
            status = "unverified"
            reason = UNVERIFIED_REASON
        else:
            if contract is not None:
                declared = True
                status = "declared"
                reason = DECLARED_REASON
            if selective and status != "unverified":
                reason = f"{reason}; recovery requires a single full run"
    if parallel:
        status = "unsupported"
        reason = PARALLEL_REASON
    return {
        "declared": declared,
        "status": status,
        "execution": execution,
        "reason": reason,
    }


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
    source_head: str
    tree_equivalent: bool

    def as_json(self, ws: runner.Workspace) -> dict[str, Any]:
        return {
            "source_run_id": self.source,
            "source_receipt_sha256": self.receipt_sha256,
            "reuse": [step["index"] for step in self.reused],
            "execute": [step.index for step in ws.steps[len(self.reused) :]],
            "reason": self.reason,
            "source_head": self.source_head,
            "target_head": ws.head,
            "source_tree": ws.tree,
            "target_tree": ws.tree,
            "tree_equivalent": self.tree_equivalent,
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


def _commit_parents(ws: runner.Workspace, head: str) -> list[str]:
    if not runner._FULL_SHA.fullmatch(head) or (
        runner._git(ws.root, "--no-replace-objects", "rev-parse", f"{head}^{{commit}}").strip()
        != head
    ):
        raise ProofUnavailable("source or target is not an exact commit")
    if (
        runner._git(ws.root, "--no-replace-objects", "rev-parse", f"{head}^{{tree}}").strip()
        != ws.tree
    ):
        raise ProofUnavailable("source and target trees differ")
    return runner._git(
        ws.root,
        "--no-replace-objects",
        "show",
        "-s",
        "--no-notes",
        "--no-show-signature",
        "--format=%P",
        head,
        "--",
    ).split()


def tree_context(ws: runner.Workspace) -> dict[str, Any]:
    """Fingerprint the Git context with only the checked-out branch tip normalized."""
    check_index(ws)
    if ws.branch is None:
        raise ProofUnavailable("tree-equivalent evidence requires a named branch")
    branch = f"refs/heads/{ws.branch}"
    if any(
        key in os.environ for key in ("GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_REPLACE_REF_BASE")
    ):
        raise ProofUnavailable("Git history overrides are unsupported")
    grafts = runner._git(
        ws.root, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"
    )
    if os.path.lexists(grafts.rstrip("\n")) or (
        runner._git(ws.root, "rev-parse", "--is-shallow-repository").strip() != "false"
    ):
        raise ProofUnavailable("grafted or shallow history is unsupported")
    if any(
        entry.startswith("160000 ")
        for entry in runner._git(ws.root, "ls-files", "--stage", "-z").split("\0")
    ):
        raise ProofUnavailable("submodule state is outside the tree proof")
    if runner._git(ws.root, "symbolic-ref", "--no-recurse", "HEAD").strip() != branch:
        raise ProofUnavailable("checked-out branch changed")
    refs = runner._git(
        ws.root, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"
    ).split("\n")
    other_refs = []
    found = False
    for ref in filter(None, refs):
        name, oid, symbolic = ref.split("\0")
        if name.startswith("refs/replace/"):
            raise ProofUnavailable("Git replacement refs are unsupported")
        if name == branch:
            if oid != ws.head or symbolic:
                raise ProofUnavailable("checked-out branch changed")
            found = True
        else:
            other_refs.append(ref)
    if not found:
        raise ProofUnavailable("checked-out branch ref is missing")
    git_dirs = []
    for option in ("--git-dir", "--git-common-dir"):
        path = Path(
            runner._git(ws.root, "rev-parse", "--path-format=absolute", option).rstrip("\n")
        )
        identity = path.stat()
        git_dirs.append([str(path), identity.st_dev, identity.st_ino])
    return {
        "version": 1,
        "parents": _commit_parents(ws, ws.head),
        "refs_sha256": digest(other_refs),
        "repository_sha256": digest(git_dirs),
    }


def plan(
    ws: runner.Workspace,
    evidence_base: Path | None,
    source: str,
    env: dict[str, str],
    *,
    active_run: str | None = None,
    tree_equivalent: bool = False,
) -> RecoveryPlan:
    """Verify the original full run and its reusable ordered prefix."""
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
        observation = payload.get("observation")
        if isinstance(observation, dict) and observation.get("execution") == "parallel":
            raise ProofUnavailable("parallel receipts cannot supply recovery proof")
        if payload.get("proof_version") != PROOF_VERSION:
            undeclared = False
            with contextlib.suppress(OSError, ValueError, runner.CiRefusal):
                undeclared = load_contract(ws) is None
            if undeclared:
                raise ProofUnavailable(
                    "source lacks current recovery proof; recovery is undeclared"
                )
            raise ProofUnavailable("source lacks current recovery proof")
        seal, _ = read_file(run_dir / "recovery-seal.json", private=True, limit=128)
        if json.loads(seal) != {"sha256": receipt_sha}:
            raise ProofUnavailable("source receipt hash mismatch")
        source_head = payload.get("head") if tree_equivalent else ws.head
        if not isinstance(source_head, str) or not runner._FULL_SHA.fullmatch(source_head):
            raise ProofUnavailable("invalid source commit")
        if tree_equivalent and source_head == ws.head:
            raise ProofUnavailable("tree-equivalent recovery requires a different source commit")
        expected = {
            "schema_version": runner.CI_SCHEMA_VERSION,
            "kind": "local_ci_run",
            "mode": "full",
            "state": "complete",
            "result": "pass" if tree_equivalent else "fail",
            "proof_version": PROOF_VERSION,
            "run_id": source,
            "worktree": str(ws.root),
            "evidence_dir": str(run_dir),
            "branch": ws.branch,
            "head": source_head,
            "expected_head": source_head,
            "final_head": source_head,
            "tree": ws.tree,
            "final_tree": ws.tree,
            "config_sha256": ws.config_sha256,
        }
        if (
            type(payload.get("schema_version")) is not int
            or type(payload.get("proof_version")) is not int
            or any(payload.get(k) != v for k, v in expected.items())
        ):
            result = "success" if tree_equivalent else "failure"
            raise ProofUnavailable(f"source is not a matching completed full {result} with proof")
        contract = load_contract(ws)
        if contract is None:
            raise ProofUnavailable("recovery is undeclared")
        check_index(ws)
        if tree_equivalent:
            source_context = payload.get("tree_proof")
            if (
                not isinstance(source_context, dict)
                or type(source_context.get("version")) is not int
            ):
                raise ProofUnavailable("source lacks current tree-equivalent proof")
            context = tree_context(ws)
            if _commit_parents(ws, source_head) != context["parents"]:
                raise ProofUnavailable("source and target commit parents differ")
            if source_context != context:
                raise ProofUnavailable("Git ref or history context changed")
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
                if tree_equivalent:
                    raise ProofUnavailable("successful source contains a failed step")
                failed = True
                declaration = contract.steps.get(step.index)
                if (
                    code < 0
                    or declaration is None
                    or not declaration.retry_safe
                    or entry.get("proof") != {"retry_safe": True}
                ):
                    raise ProofUnavailable(f"source step {step.index} has ambiguous cleanup")
        if not failed and not tree_equivalent:
            raise ProofUnavailable("source failure is missing")
        _check_newer_runs(ws, run_dir, active_run)
        reused, reason = _prefix(ws, contract, steps, env, tree_equivalent=tree_equivalent)
        return RecoveryPlan(source, receipt_sha, reused, reason, source_head, tree_equivalent)
    except (OSError, ValueError, RecursionError, runner.CiRefusal) as error:
        detail = (
            str(error)
            if isinstance(error, (ProofUnavailable, runner.CiRefusal))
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
    steps: list[dict],
    env: dict[str, str],
    *,
    tree_equivalent: bool,
) -> tuple[tuple[dict, ...], str]:
    reused: list[dict] = []
    for step, entry in zip(ws.steps, steps, strict=True):
        if entry["status"] != "pass":
            reason = f"step {step.index} did not pass in source"
            break
        declaration = contract.steps.get(step.index)
        if declaration is None:
            reason = f"step {step.index} has no declared proof"
            break
        if tree_equivalent and not declaration.metadata_independent:
            reason = f"step {step.index} is not declared metadata-independent"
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
        reason = "all steps have matching tree-equivalent proof"
    return tuple(reused), reason
