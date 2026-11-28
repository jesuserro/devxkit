"""Bounded Git closure for validated sandbox-worker changes.

The worker writes only ignored ``.agent-runs`` evidence.  A resident Herdr
bridge, running with its existing Git authority, consumes that evidence and
performs the mechanical commit -> push -> Draft PR -> Delivery Pack sequence.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import github
from .config import AgentConfig, load_agent_config
from .delivery_pack import DELIVERY_PACK_MARKER_V1
from .dispatch import _herdr_caller
from .metadata import MetadataError, SliceMetadata, read_metadata
from .ops import PrCreateError, build_pr_create_plan, create_pr_for_issue
from .publication import PublicationError, publish_delivery_pack
from .validate import ValidationCommandResult, ValidationReport

CLOSURE_SCHEMA_VERSION = 1
VALIDATION_EVIDENCE_SCHEMA_VERSION = 1
_VALID_STATES = frozenset({"pending", "committed", "pushed", "pr_created", "completed"})
_SAFE_STATUS = frozenset({" M", "M ", "MM", " A", "A ", "AM", " D", "D ", "??"})


class ClosureError(RuntimeError):
    """Raised when closure evidence or repository identity is unsafe."""


@dataclass(frozen=True, slots=True)
class ClosureResult:
    issue_number: int
    state: str
    request_path: Path
    commit_head: str = ""
    pr_url: str = ""
    delivery_pack_comment_id: int | None = None
    already_completed: bool = False


def read_closure_request(
    cwd: Path,
    issue_number: int,
    *,
    config: AgentConfig | None = None,
) -> ClosureResult | None:
    """Return an existing closure signal so worker retries do not revalidate."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    path = root / effective.runs_dir / str(issue_number) / "closure" / "request.json"
    if not path.is_file():
        return None
    payload = _read_json(path, "closure request")
    if payload.get("schema_version") != CLOSURE_SCHEMA_VERSION:
        raise ClosureError("existing closure request has an unsupported schema")
    if payload.get("issue_number") != issue_number:
        raise ClosureError("existing closure request issue mismatch")
    return _result(path, payload, already_completed=payload.get("state") == "completed")


def write_validation_evidence(
    cwd: Path,
    report: ValidationReport,
    *,
    config: AgentConfig | None = None,
) -> Path:
    """Persist the exact post-validation worktree and command results."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    run_dir = root / effective.runs_dir / str(report.issue_number)
    metadata = read_metadata(run_dir)
    if metadata.issue_number != report.issue_number:
        raise ClosureError("metadata issue_number does not match validation report")
    branch = github.current_branch(root)
    if branch != metadata.target_branch or report.target_branch != metadata.target_branch:
        raise ClosureError("validation evidence branch does not match slice metadata")
    snapshot = _worktree_snapshot(root)
    payload = {
        "schema_version": VALIDATION_EVIDENCE_SCHEMA_VERSION,
        "issue_number": report.issue_number,
        "workspace": str(root.resolve()),
        "repository": _repository_identity(root),
        "branch": branch,
        "base_head": github.current_head(root),
        "passed": report.passed,
        "commands": [_command_payload(item) for item in report.commands],
        "required_skills_status": (
            report.required_skills_check.status
            if report.required_skills_check is not None
            else "skip"
        ),
        "changed_files": snapshot,
        "worktree_fingerprint": _snapshot_fingerprint(snapshot),
        "recorded_at": _utc_now(),
    }
    path = run_dir / "validation-evidence.json"
    _write_json(path, payload)
    return path


def create_closure_request(
    cwd: Path,
    issue_number: int,
    *,
    config: AgentConfig | None = None,
) -> ClosureResult:
    """Create an idempotent worker-to-bridge closure signal without Git mutation."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    run_dir = root / effective.runs_dir / str(issue_number)
    metadata = _read_matching_metadata(run_dir, issue_number)
    evidence_path = run_dir / "validation-evidence.json"
    evidence = _read_json(evidence_path, "validation evidence")
    _verify_validation_evidence(root, metadata, evidence, effective)

    # Reuse the existing PR-body readiness contract before asking another actor
    # to mutate Git.  Upstream is intentionally the closure actor's job.
    plan = build_pr_create_plan(root, issue_number)
    body_blockers = tuple(
        blocker for blocker in plan.create_pr_blockers if blocker != "branch has no upstream remote"
    )
    if body_blockers:
        raise ClosureError("closure request blocked:\n" + _bullet_list(body_blockers))

    request_path = run_dir / "closure" / "request.json"
    evidence_sha256 = _sha256_file(evidence_path)
    if request_path.is_file():
        existing = _read_json(request_path, "closure request")
        _verify_request_identity(root, metadata, existing, evidence, evidence_sha256)
        return _result(request_path, existing, already_completed=existing["state"] == "completed")

    payload = {
        "schema_version": CLOSURE_SCHEMA_VERSION,
        "request_id": str(uuid4()),
        "issue_number": issue_number,
        "workspace": str(root.resolve()),
        "repository": str(evidence["repository"]),
        "expected_branch": metadata.target_branch,
        "base_branch": metadata.base_branch,
        "base_head": str(evidence["base_head"]),
        "expected_remote_head": _local_remote_head(root, metadata.target_branch),
        "validation_evidence_path": str(evidence_path.resolve()),
        "validation_evidence_sha256": evidence_sha256,
        "worktree_fingerprint": str(evidence["worktree_fingerprint"]),
        "changed_files": evidence["changed_files"],
        "commit_message": f"#{issue_number} {metadata.issue_title}",
        "state": "pending",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
        "commit_head": "",
        "pr_url": "",
        "delivery_pack_comment_id": None,
        "last_error": "",
        "authority": {
            "commit_feature_branch": True,
            "push_feature_branch": True,
            "draft_pr": True,
            "delivery_pack": True,
            "merge": False,
            "ready_for_review": False,
            "release": False,
            "deploy": False,
        },
    }
    _write_json(request_path, payload)
    return _result(request_path, payload)


def list_closure_requests(
    cwd: Path,
    *,
    issue_number: int | None = None,
    config: AgentConfig | None = None,
) -> tuple[Path, ...]:
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    if issue_number is not None:
        path = root / effective.runs_dir / str(issue_number) / "closure" / "request.json"
        return (path,) if path.is_file() else ()
    return tuple(sorted((root / effective.runs_dir).glob("*/closure/request.json")))


def run_pending_closures_once(
    cwd: Path,
    *,
    issue_number: int | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[ClosureResult, ...]:
    """Consume pending/resumable closure requests from a verified Herdr caller."""
    _herdr_caller(env if env is not None else os.environ)
    results: list[ClosureResult] = []
    for path in list_closure_requests(cwd, issue_number=issue_number):
        try:
            payload = _read_json(path, "closure request")
            if payload.get("state") == "completed":
                continue
            results.append(execute_closure(cwd, int(payload["issue_number"]), env=env))
        except (
            ClosureError,
            github.GitHubCliError,
            MetadataError,
            PrCreateError,
            PublicationError,
            KeyError,
            TypeError,
            ValueError,
        ):
            # execute_closure persists a bounded error.  One bad slice must not
            # terminate the resident bridge or authorize a blind retry.
            continue
    return tuple(results)


def execute_closure(
    cwd: Path,
    issue_number: int,
    *,
    env: Mapping[str, str] | None = None,
    config: AgentConfig | None = None,
) -> ClosureResult:
    """Resume one verified mechanical closure through its durable checkpoints."""
    caller = _herdr_caller(env if env is not None else os.environ)
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    run_dir = root / effective.runs_dir / str(issue_number)
    metadata = _read_matching_metadata(run_dir, issue_number)
    request_path = run_dir / "closure" / "request.json"
    payload = _read_json(request_path, "closure request")
    evidence_path = Path(str(payload.get("validation_evidence_path", "")))
    evidence = _read_json(evidence_path, "validation evidence")

    try:
        _verify_validation_evidence_static(root, metadata, evidence, effective)
        _verify_request_identity(
            root,
            metadata,
            payload,
            evidence,
            _sha256_file(evidence_path),
        )
        payload["caller"] = caller
        if payload["state"] == "completed":
            return _result(request_path, payload, already_completed=True)

        commit_head = _ensure_commit(root, metadata, payload, evidence)
        _checkpoint(request_path, payload, "committed", commit_head=commit_head)

        _ensure_push(root, metadata.target_branch, payload, commit_head)
        _checkpoint(request_path, payload, "pushed")

        pr_url = create_pr_for_issue(root, issue_number)
        _checkpoint(request_path, payload, "pr_created", pr_url=pr_url)

        pack_path = _write_delivery_pack(run_dir, metadata, evidence, commit_head)
        published = publish_delivery_pack(root, issue_number, pack_path)
        _checkpoint(
            request_path,
            payload,
            "completed",
            delivery_pack_comment_id=published.comment_id,
        )
        return _result(request_path, payload)
    except Exception as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        payload["last_error"] = f"{type(error).__name__}: {error}"
        payload["updated_at"] = _utc_now()
        _write_json(request_path, payload)
        if isinstance(
            error,
            (ClosureError, github.GitHubCliError, MetadataError, PrCreateError, PublicationError),
        ):
            raise
        raise ClosureError(str(error)) from error


def render_closure_result(result: ClosureResult) -> str:
    lines = [
        f"Closure #{result.issue_number}: {result.state}",
        f"Request: {result.request_path}",
    ]
    if result.commit_head:
        lines.append(f"HEAD: {result.commit_head}")
    if result.pr_url:
        lines.append(f"Draft PR: {result.pr_url}")
    if result.delivery_pack_comment_id is not None:
        lines.append(f"Delivery Pack comment: {result.delivery_pack_comment_id}")
    lines.append("Authority: merge=no ready=no release=no deploy=no")
    return "\n".join(lines) + "\n"


def _verify_validation_evidence(
    root: Path,
    metadata: SliceMetadata,
    evidence: dict[str, Any],
    config: AgentConfig,
) -> None:
    problems = _validation_evidence_static_problems(root, metadata, evidence, config)
    snapshot = _worktree_snapshot(root)
    if not snapshot:
        problems.append("validated worktree contains no implementation changes")
    if evidence.get("changed_files") != snapshot:
        problems.append("worktree changed after validation")
    if evidence.get("worktree_fingerprint") != _snapshot_fingerprint(snapshot):
        problems.append("validation worktree fingerprint mismatch")
    if evidence.get("base_head") != github.current_head(root):
        problems.append("HEAD changed after validation")
    if problems:
        raise ClosureError("closure evidence refused:\n" + _bullet_list(problems))


def _verify_validation_evidence_static(
    root: Path,
    metadata: SliceMetadata,
    evidence: dict[str, Any],
    config: AgentConfig,
) -> None:
    problems = _validation_evidence_static_problems(root, metadata, evidence, config)
    if problems:
        raise ClosureError("closure evidence refused:\n" + _bullet_list(problems))


def _validation_evidence_static_problems(
    root: Path,
    metadata: SliceMetadata,
    evidence: dict[str, Any],
    config: AgentConfig,
) -> list[str]:
    problems: list[str] = []
    if evidence.get("schema_version") != VALIDATION_EVIDENCE_SCHEMA_VERSION:
        problems.append("unsupported validation evidence schema")
    if evidence.get("issue_number") != metadata.issue_number:
        problems.append("validation evidence issue mismatch")
    if evidence.get("workspace") != str(root.resolve()):
        problems.append("validation evidence workspace mismatch")
    if evidence.get("repository") != _repository_identity(root):
        problems.append("validation evidence repository mismatch")
    if evidence.get("branch") != metadata.target_branch:
        problems.append("validation evidence branch mismatch")
    if evidence.get("passed") is not True:
        problems.append("validation evidence does not record PASS")
    commands = evidence.get("commands")
    if not isinstance(commands, list) or [item.get("command") for item in commands] != list(
        config.validation_commands
    ):
        problems.append("validation evidence commands do not match configured validation")
    elif any(item.get("exit_code") != 0 for item in commands):
        problems.append("validation evidence contains a failed command")
    if evidence.get("required_skills_status") == "fail":
        problems.append("required skills validation failed")
    return problems


def _verify_request_identity(
    root: Path,
    metadata: SliceMetadata,
    request: dict[str, Any],
    evidence: dict[str, Any],
    evidence_sha256: str,
) -> None:
    state = request.get("state")
    problems: list[str] = []
    if request.get("schema_version") != CLOSURE_SCHEMA_VERSION:
        problems.append("unsupported closure request schema")
    if state not in _VALID_STATES:
        problems.append(f"unsupported closure state {state!r}")
    if request.get("issue_number") != metadata.issue_number:
        problems.append("closure request issue mismatch")
    if request.get("workspace") != str(root.resolve()):
        problems.append("closure request workspace mismatch")
    if request.get("repository") != _repository_identity(root):
        problems.append("closure request repository mismatch")
    if request.get("expected_branch") != metadata.target_branch:
        problems.append("closure request branch mismatch")
    if request.get("base_branch") != metadata.base_branch:
        problems.append("closure request base branch mismatch")
    if request.get("base_head") != evidence.get("base_head"):
        problems.append("closure request base HEAD mismatch")
    if github.current_branch(root) != metadata.target_branch:
        problems.append("current branch does not match closure request")
    if request.get("validation_evidence_sha256") != evidence_sha256:
        problems.append("validation evidence digest changed")
    if request.get("worktree_fingerprint") != evidence.get("worktree_fingerprint"):
        problems.append("closure request and validation fingerprint differ")
    if request.get("changed_files") != evidence.get("changed_files"):
        problems.append("closure request and validation changed files differ")
    authority = request.get("authority")
    if not isinstance(authority, dict) or any(
        authority.get(item) is not False
        for item in ("merge", "ready_for_review", "release", "deploy")
    ):
        problems.append("closure request exceeds bounded authority")
    if problems:
        raise ClosureError("closure request refused:\n" + _bullet_list(problems))


def _ensure_commit(
    root: Path,
    metadata: SliceMetadata,
    payload: dict[str, Any],
    evidence: dict[str, Any],
) -> str:
    base_head = str(payload["base_head"])
    current_head = github.current_head(root)
    recorded_head = str(payload.get("commit_head", ""))
    if recorded_head:
        if current_head != recorded_head:
            raise ClosureError(
                f"local HEAD moved from closure commit {recorded_head} to {current_head}"
            )
        if _worktree_snapshot(root):
            raise ClosureError("working tree is dirty after recorded closure commit")
        return recorded_head
    if current_head != base_head:
        adopted = _adopt_interrupted_commit(root, metadata, payload, evidence, current_head)
        if adopted:
            return current_head
        raise ClosureError(f"local HEAD moved from validated base {base_head} to {current_head}")

    snapshot = _worktree_snapshot(root)
    if _snapshot_content(snapshot) != _snapshot_content(evidence.get("changed_files")):
        raise ClosureError("working tree no longer matches validated changed files")
    paths = [str(item["path"]) for item in snapshot]
    if not paths:
        raise ClosureError("no validated files to commit")
    github._run(["git", "add", "--", *paths], cwd=root)
    staged = _staged_paths(root)
    if staged != sorted(paths):
        raise ClosureError("staged files do not exactly match validated changed files")
    github._run(["git", "commit", "-m", str(payload["commit_message"])], cwd=root)
    head = github.current_head(root)
    if _worktree_snapshot(root):
        raise ClosureError("working tree is not clean after closure commit")
    return head


def _adopt_interrupted_commit(
    root: Path,
    metadata: SliceMetadata,
    payload: dict[str, Any],
    evidence: dict[str, Any],
    current_head: str,
) -> bool:
    if _worktree_snapshot(root):
        return False
    parent = github._run(["git", "rev-parse", f"{current_head}^"], cwd=root).stdout.strip()
    if parent != payload["base_head"]:
        return False
    subject = github._run(
        ["git", "show", "-s", "--format=%s", current_head], cwd=root
    ).stdout.strip()
    if subject != payload["commit_message"]:
        return False
    changed = _commit_paths(root, current_head)
    expected = sorted(str(item["path"]) for item in evidence["changed_files"])
    return metadata.target_branch == github.current_branch(root) and changed == expected


def _ensure_push(root: Path, branch: str, payload: dict[str, Any], commit_head: str) -> None:
    remote_head = _remote_head(root, branch)
    expected = str(payload.get("expected_remote_head", ""))
    if remote_head == commit_head:
        github._run(["git", "branch", "--set-upstream-to", f"origin/{branch}", branch], cwd=root)
        return
    if remote_head != expected:
        observed = remote_head or "(absent)"
        wanted = expected or "(absent)"
        raise ClosureError(f"remote branch moved: observed {observed}; expected {wanted}")
    github._run(
        ["git", "push", "--set-upstream", "origin", f"HEAD:refs/heads/{branch}"],
        cwd=root,
    )
    verified = _remote_head(root, branch)
    if verified != commit_head:
        raise ClosureError(f"remote HEAD {verified!r} does not match closure commit {commit_head}")


def _write_delivery_pack(
    run_dir: Path,
    metadata: SliceMetadata,
    evidence: dict[str, Any],
    head: str,
) -> Path:
    pr_body = (run_dir / "pr-body.md").read_text(encoding="utf-8").strip()
    commands = "\n".join(f"- PASS: `{item['command']}`" for item in evidence["commands"])
    paths = ", ".join(f"`{item['path']}`" for item in evidence["changed_files"])
    body = (
        f"{DELIVERY_PACK_MARKER_V1}\n"
        "# IMPLEMENTER DELIVERY PACK v1\n\n"
        "STATUS: IMPLEMENTER_STOP\n"
        f"HEAD: {head}\n"
        f"BRANCH: {metadata.target_branch}\n\n"
        "## EVIDENCE PACK\n\n"
        f"- Change summary: {metadata.issue_title}\n"
        f"- Files changed: {paths}\n"
        "- Implementer Validation:\n"
        f"{commands}\n"
        "- Deviations from Director Contract: see the reused implementation report below.\n\n"
        "## REUSED PR BODY / IMPLEMENTATION REPORT\n\n"
        f"{pr_body}\n\n"
        "## AUTHORITY BOUNDARY\n\n"
        "- [x] Draft PR only; no Ready-for-Review transition.\n"
        "- [x] No merge, release, or deployment authority exercised.\n"
    )
    path = run_dir / "delivery-pack.md"
    path.write_text(body, encoding="utf-8")
    return path


def _worktree_snapshot(root: Path) -> list[dict[str, str]]:
    completed = github._run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=root
    )
    entries = completed.stdout.split("\0")
    snapshot: list[dict[str, str]] = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            raise ClosureError("unable to parse changed-file status safely")
        status, path = entry[:2], entry[3:]
        if status not in _SAFE_STATUS or "\n" in path or not path:
            raise ClosureError(f"ambiguous changed file refused: {status} {path!r}")
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root.resolve()):
            raise ClosureError(f"changed file escapes repository: {path!r}")
        digest = "deleted" if not resolved.is_file() else _sha256_file(resolved)
        snapshot.append({"status": status, "path": path, "sha256": digest})
    return sorted(snapshot, key=lambda item: item["path"])


def _staged_paths(root: Path) -> list[str]:
    output = github._run(["git", "diff", "--cached", "--name-only", "-z"], cwd=root).stdout
    return sorted(path for path in output.split("\0") if path)


def _commit_paths(root: Path, head: str) -> list[str]:
    output = github._run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", head], cwd=root
    ).stdout
    return sorted(path for path in output.split("\0") if path)


def _repository_identity(root: Path) -> str:
    value = github._run(["git", "config", "--get", "remote.origin.url"], cwd=root).stdout.strip()
    if not value:
        raise ClosureError("remote.origin.url is required for closure repository identity")
    return value


def _local_remote_head(root: Path, branch: str) -> str:
    completed = github._run(
        ["git", "rev-parse", "--verify", f"refs/remotes/origin/{branch}"],
        cwd=root,
        allow_failure=True,
    )
    value = completed.stdout.strip() if completed.returncode == 0 else ""
    if value and re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ClosureError("local remote-tracking HEAD is malformed")
    return value


def _remote_head(root: Path, branch: str) -> str:
    completed = github._run(
        ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], cwd=root
    )
    output = completed.stdout.strip()
    if not output:
        return ""
    lines = output.splitlines()
    if len(lines) != 1:
        raise ClosureError("remote branch identity is ambiguous")
    head, _, ref = lines[0].partition("\t")
    if ref != f"refs/heads/{branch}" or re.fullmatch(r"[0-9a-f]{40}", head) is None:
        raise ClosureError("remote branch identity is malformed")
    return head


def _read_matching_metadata(run_dir: Path, issue_number: int) -> SliceMetadata:
    metadata = read_metadata(run_dir)
    if metadata.issue_number != issue_number:
        raise ClosureError("metadata issue_number does not match requested issue")
    return metadata


def _command_payload(item: ValidationCommandResult) -> dict[str, Any]:
    return {
        "command": item.command,
        "exit_code": item.exit_code,
        "duration_seconds": item.duration_seconds,
    }


def _snapshot_fingerprint(snapshot: list[dict[str, str]]) -> str:
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _snapshot_content(value: Any) -> list[tuple[str, str]]:
    if not isinstance(value, list):
        return []
    content: list[tuple[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            return []
        path = item.get("path")
        digest = item.get("sha256")
        if not isinstance(path, str) or not isinstance(digest, str):
            return []
        content.append((path, digest))
    return sorted(content)


def _checkpoint(path: Path, payload: dict[str, Any], state: str, **values: Any) -> None:
    payload.update(values)
    payload["state"] = state
    payload["last_error"] = ""
    payload["updated_at"] = _utc_now()
    _write_json(path, payload)


def _result(
    path: Path, payload: dict[str, Any], *, already_completed: bool = False
) -> ClosureResult:
    comment_id = payload.get("delivery_pack_comment_id")
    return ClosureResult(
        issue_number=int(payload["issue_number"]),
        state=str(payload["state"]),
        request_path=path,
        commit_head=str(payload.get("commit_head", "")),
        pr_url=str(payload.get("pr_url", "")),
        delivery_pack_comment_id=int(comment_id) if isinstance(comment_id, int) else None,
        already_completed=already_completed,
    )


def _read_json(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise ClosureError(f"{label} not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ClosureError(f"{label} is invalid JSON: {path}") from error
    if not isinstance(payload, dict):
        raise ClosureError(f"{label} must be a JSON object: {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _bullet_list(items: tuple[str, ...] | list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)
