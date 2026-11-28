"""Read-only release planning and explicitly confirmed publication."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

STABLE_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")

CommandRunner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]
Which = Callable[[str], str | None]


class ReleaseError(RuntimeError):
    """Raised when release inspection or publication cannot proceed safely."""


class ReleaseState(StrEnum):
    FRESH = "FRESH"
    LOCAL_TAG_ONLY = "LOCAL_TAG_ONLY"
    RESUMABLE = "RESUMABLE"
    ALREADY_RELEASED = "ALREADY_RELEASED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class ReleaseVersion:
    value: str
    tag: str
    notes_path: Path


@dataclass(frozen=True)
class ReleasePlan:
    root: Path
    repository: str
    branch: str
    working_tree: str
    head: str
    origin_main: str
    main_synchronized: bool
    version: ReleaseVersion
    previous_tag: str | None
    local_tag_status: str
    remote_tag_status: str
    github_release_status: str
    github_release_url: str | None
    release_notes_present: bool
    state: ReleaseState
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    can_create: bool
    planned_operations: tuple[str, ...]


def parse_version(value: str) -> ReleaseVersion:
    """Validate stable numeric SemVer and derive its tag and notes path."""
    if not STABLE_SEMVER.fullmatch(value):
        raise ReleaseError(
            "version must use stable numeric MAJOR.MINOR.PATCH without a v prefix "
            "or prerelease suffix"
        )
    tag = f"v{value}"
    return ReleaseVersion(value=value, tag=tag, notes_path=Path("releases") / f"{tag}.md")


def _semver_key(version: ReleaseVersion) -> tuple[int, int, int]:
    major, minor, patch = version.value.split(".")
    return int(major), int(minor), int(patch)


def _previous_stable_tag(tags: list[str], target: ReleaseVersion) -> str | None:
    target_key = _semver_key(target)
    candidates: list[tuple[tuple[int, int, int], str]] = []
    for tag in tags:
        if not tag.startswith("v"):
            continue
        try:
            candidate = parse_version(tag.removeprefix("v"))
        except ReleaseError:
            continue
        candidate_key = _semver_key(candidate)
        if candidate_key < target_key:
            candidates.append((candidate_key, candidate.tag))
    if not candidates:
        return None
    return max(candidates)[1]


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        check=False,
        text=True,
        capture_output=True,
    )


def _required(result: subprocess.CompletedProcess[str], description: str) -> str:
    if result.returncode == 0:
        return result.stdout.strip()
    detail = (result.stderr or result.stdout).strip()
    message = f"unable to {description}"
    if detail:
        message = f"{message}: {detail}"
    raise ReleaseError(message)


def _remote_tag_head(output: str, tag: str) -> str | None:
    refs = {}
    for line in output.splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2:
            refs[fields[1]] = fields[0]
    return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")


def _planned_operations(state: ReleaseState, version: ReleaseVersion) -> tuple[str, ...]:
    title = f"Release {version.tag}"
    release = (
        f"gh release create {version.tag} --title '{title}' "
        f"--notes-file {version.notes_path.as_posix()} --verify-tag"
    )
    if state is ReleaseState.FRESH:
        return (
            f"git tag -a {version.tag} -m '{title}' <HEAD>",
            f"git push origin {version.tag}",
            release,
        )
    if state is ReleaseState.LOCAL_TAG_ONLY:
        return (f"git push origin {version.tag}", release)
    if state is ReleaseState.RESUMABLE:
        return (release,)
    return ()


def build_release_plan(
    cwd: Path,
    version_value: str,
    *,
    runner: CommandRunner | None = None,
    which: Which | None = None,
) -> ReleasePlan:
    """Inspect repository and GitHub state without making any changes."""
    version = parse_version(version_value)
    run = runner or _run
    find_executable = which or shutil.which

    root_text = _required(
        run(["git", "rev-parse", "--show-toplevel"], cwd),
        "resolve the Git repository root",
    )
    root = Path(root_text).resolve()
    head = _required(run(["git", "rev-parse", "HEAD"], root), "resolve HEAD")

    branch_result = run(["git", "symbolic-ref", "--short", "-q", "HEAD"], root)
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else "DETACHED"
    working_tree_output = _required(
        run(["git", "status", "--porcelain"], root),
        "inspect the working tree",
    )
    working_tree = "dirty" if working_tree_output else "clean"

    blockers: list[str] = []
    warnings: list[str] = []
    if branch != "main":
        blockers.append(f"current branch must be main (found {branch})")
    if working_tree != "clean":
        blockers.append("working tree must be clean")

    origin_result = run(["git", "remote", "get-url", "origin"], root)
    origin_exists = origin_result.returncode == 0 and bool(origin_result.stdout.strip())
    repository = origin_result.stdout.strip() if origin_exists else str(root)
    if not origin_exists:
        blockers.append("origin remote is missing")

    origin_main_result = run(["git", "rev-parse", "--verify", "refs/remotes/origin/main"], root)
    origin_main = (
        origin_main_result.stdout.strip() if origin_main_result.returncode == 0 else "missing"
    )
    main_synchronized = origin_main == head
    if not main_synchronized:
        blockers.append("HEAD must equal origin/main")

    notes_present = (root / version.notes_path).is_file()
    if not notes_present:
        blockers.append(f"release notes are missing: {version.notes_path.as_posix()}")

    previous_result = run(
        ["git", "tag", "--merged", "HEAD"],
        root,
    )
    previous_tags = previous_result.stdout.splitlines() if previous_result.returncode == 0 else []
    previous_tag = _previous_stable_tag(previous_tags, version)

    local_result = run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{version.tag}^{{}}"],
        root,
    )
    local_head = local_result.stdout.strip() if local_result.returncode == 0 else None
    local_tag_status = "missing" if local_head is None else "at HEAD"
    if local_head is not None and local_head != head:
        local_tag_status = f"conflict ({local_head})"
        blockers.append(f"local tag {version.tag} does not point to HEAD")

    remote_head: str | None = None
    if origin_exists:
        remote_result = run(
            [
                "git",
                "ls-remote",
                "--tags",
                "origin",
                f"refs/tags/{version.tag}",
                f"refs/tags/{version.tag}^{{}}",
            ],
            root,
        )
        if remote_result.returncode != 0:
            blockers.append(f"unable to inspect remote tag {version.tag}")
        else:
            remote_head = _remote_tag_head(remote_result.stdout, version.tag)
    remote_tag_status = "missing" if remote_head is None else "at HEAD"
    if remote_head is not None and remote_head != head:
        remote_tag_status = f"conflict ({remote_head})"
        blockers.append(f"remote tag {version.tag} does not point to HEAD")

    release_exists = False
    release_url: str | None = None
    github_release_status = "unknown"
    if find_executable("gh") is None:
        blockers.append("gh executable is missing")
    else:
        auth_result = run(["gh", "auth", "status"], root)
        if auth_result.returncode != 0:
            blockers.append("gh authentication is not ready")
        else:
            release_result = run(
                ["gh", "release", "view", version.tag, "--json", "tagName,url"],
                root,
            )
            if release_result.returncode == 0:
                try:
                    payload = json.loads(release_result.stdout)
                except json.JSONDecodeError:
                    blockers.append("gh release view returned invalid JSON")
                else:
                    release_exists = True
                    release_url = str(payload.get("url") or "") or None
                    github_release_status = "exists"
            elif "not found" in (release_result.stderr or "").lower():
                github_release_status = "missing"
            else:
                blockers.append("unable to inspect GitHub Release state")

    tag_conflict = (local_head is not None and local_head != head) or (
        remote_head is not None and remote_head != head
    )
    if tag_conflict:
        state = ReleaseState.CONFLICT
    elif release_exists:
        if remote_head == head:
            state = ReleaseState.ALREADY_RELEASED
            warnings.append(f"{version.tag} is already released; no operations are required")
        else:
            state = ReleaseState.CONFLICT
            blockers.append("GitHub Release exists but the remote tag does not point to HEAD")
    elif remote_head == head:
        state = ReleaseState.RESUMABLE
        warnings.append(
            "remote tag already points to HEAD; resume with GitHub Release creation only"
        )
    elif local_head == head:
        state = ReleaseState.LOCAL_TAG_ONLY
        warnings.append(
            "local tag already points to HEAD; push that tag before creating the release"
        )
    else:
        state = ReleaseState.FRESH

    planned_operations = _planned_operations(state, version)
    can_create = not blockers and state in {
        ReleaseState.FRESH,
        ReleaseState.LOCAL_TAG_ONLY,
        ReleaseState.RESUMABLE,
    }
    return ReleasePlan(
        root=root,
        repository=repository,
        branch=branch,
        working_tree=working_tree,
        head=head,
        origin_main=origin_main,
        main_synchronized=main_synchronized,
        version=version,
        previous_tag=previous_tag,
        local_tag_status=local_tag_status,
        remote_tag_status=remote_tag_status,
        github_release_status=github_release_status,
        github_release_url=release_url,
        release_notes_present=notes_present,
        state=state,
        blockers=tuple(blockers),
        warnings=tuple(warnings),
        can_create=can_create,
        planned_operations=planned_operations,
    )


def execute_release_plan(
    plan: ReleasePlan,
    *,
    runner: CommandRunner | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Execute a previously validated release plan in safe resume order."""
    if plan.state is ReleaseState.ALREADY_RELEASED:
        return ()
    if not plan.can_create:
        raise ReleaseError("release is blocked; review the plan blockers")
    run = runner or _run
    commands: list[list[str]] = []
    title = f"Release {plan.version.tag}"
    if plan.state is ReleaseState.FRESH:
        commands.append(
            [
                "git",
                "tag",
                "-a",
                plan.version.tag,
                "-m",
                title,
                plan.head,
            ]
        )
    if plan.state in {ReleaseState.FRESH, ReleaseState.LOCAL_TAG_ONLY}:
        commands.append(["git", "push", "origin", plan.version.tag])
    commands.append(
        [
            "gh",
            "release",
            "create",
            plan.version.tag,
            "--title",
            title,
            "--notes-file",
            plan.version.notes_path.as_posix(),
            "--verify-tag",
        ]
    )

    executed: list[tuple[str, ...]] = []
    for argv in commands:
        result = run(argv, plan.root)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            command = " ".join(argv)
            message = f"command failed: {command}"
            if detail:
                message = f"{message}: {detail}"
            raise ReleaseError(message)
        executed.append(tuple(argv))
    return tuple(executed)


def render_release_plan(plan: ReleasePlan) -> str:
    """Render the complete human-readable release decision."""
    blockers = "\n".join(f"- {item}" for item in plan.blockers) or "- none"
    warnings = "\n".join(f"- {item}" for item in plan.warnings) or "- none"
    operations = (
        "\n".join(f"{index}. {item}" for index, item in enumerate(plan.planned_operations, 1))
        or "none"
    )
    github_release = plan.github_release_status
    if plan.github_release_url:
        github_release = f"{github_release} ({plan.github_release_url})"
    return (
        "Release plan\n\n"
        f"Repository: {plan.repository}\n"
        f"Current branch: {plan.branch}\n"
        f"Working tree: {plan.working_tree}\n"
        f"HEAD: {plan.head}\n"
        f"origin/main: {plan.origin_main}\n"
        f"Main synchronized: {'YES' if plan.main_synchronized else 'NO'}\n"
        f"Version: {plan.version.value}\n"
        f"Tag: {plan.version.tag}\n"
        f"Previous tag: {plan.previous_tag or 'none'}\n"
        f"Local tag status: {plan.local_tag_status}\n"
        f"Remote tag status: {plan.remote_tag_status}\n"
        f"GitHub Release status: {github_release}\n"
        f"Release notes: {plan.version.notes_path.as_posix()}\n"
        f"Release notes present: {'YES' if plan.release_notes_present else 'NO'}\n"
        f"Release state: {plan.state.value}\n\n"
        f"Blockers:\n{blockers}\n\n"
        f"Warnings:\n{warnings}\n\n"
        f"Can create: {'YES' if plan.can_create else 'NO'}\n\n"
        f"Planned operations:\n{operations}\n"
    )
