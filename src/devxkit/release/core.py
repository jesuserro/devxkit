"""Read-only release planning and explicitly confirmed publication."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from .identity import (
    GitHubAccount,
    LocalTag,
    Reason,
    ScopedTagger,
    TaggerIdentity,
    Verdict,
    read_github_account,
    read_local_tag,
    replacement_tagger,
)

STABLE_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_GH007 = re.compile(r"\bGH007\b")
_USERINFO = re.compile(r"(?<=://)[^/\s]+@")
_SHA = re.compile(r"[0-9a-f]{40}")
_LS_REMOTE_LINE = re.compile(r"([0-9a-f]{40})\t(refs/\S+)")
_GITHUB_REPOSITORY = re.compile(
    r"(?:https://(?:[^@/\s]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"(?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
    re.ASCII,
)


class CommandRunner(Protocol):
    """Run one command. ``env`` adds variables for that command only."""

    def __call__(
        self, argv: list[str], cwd: Path, *, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]: ...


Which = Callable[[str], str | None]


class ReleaseError(RuntimeError):
    """Raised when release inspection or publication cannot proceed safely."""


class HoldCode(StrEnum):
    """Typed stop reasons for a publication that cannot proceed safely."""

    STATE_CHANGED = "release_state_changed"
    TAG_CHANGED = "local_tag_changed"
    TAG_FAILED = "tag_creation_failed"
    PUSH_FAILED = "tag_push_failed"
    RELEASE_FAILED = "release_create_failed"
    GH007_REJECTED = "gh007_push_rejected"


class ReleaseHold(ReleaseError):
    """A fail-closed stop with a typed code and a redacted message."""

    def __init__(self, code: HoldCode, detail: str) -> None:
        super().__init__(f"HOLD [{code.value}]: {detail}")
        self.code = code


class ReleaseState(StrEnum):
    FRESH = "FRESH"
    LOCAL_TAG_ONLY = "LOCAL_TAG_ONLY"
    RESUMABLE = "RESUMABLE"
    ALREADY_RELEASED = "ALREADY_RELEASED"
    CONFLICT = "CONFLICT"
    REJECTED_LOCAL_TAG = "REJECTED_LOCAL_TAG"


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
    tagger: TaggerIdentity | None = None
    local_tag_object: str | None = None
    scoped_tagger: ScopedTagger | None = None
    # Exact tag object the operator authorized for replacement, if any.
    recover_rejected_tag: str | None = None
    notes_sha256: str | None = None
    remote_tag_object: str | None = None
    github_repository: str | None = None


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


def _run(
    argv: list[str], cwd: Path, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            check=False,
            text=True,
            capture_output=True,
            env={**os.environ, **env} if env else None,
        )
    except OSError:
        # A missing executable is a failed command, never a traceback.
        return subprocess.CompletedProcess(argv, 127, "", "")


def _required(result: subprocess.CompletedProcess[str], description: str) -> str:
    if result.returncode == 0:
        return result.stdout.strip()
    # Subprocess output can carry a URL, token or private address: never show it.
    raise ReleaseError(f"unable to {description}")


def _ls_remote(
    run: CommandRunner, root: Path, refs: list[str], *, tags: bool = False
) -> dict[str, str] | None:
    """Read live remote refs, failing closed (``None``) on any irregularity.

    A failure, a malformed row, a duplicate, a ref that was not requested, or a
    peeled row without its tag object all count as irregular.
    """
    argv = ["git", "ls-remote", *(["--tags"] if tags else []), "origin", *refs]
    result = run(argv, root)
    if result.returncode != 0:
        return None
    found: dict[str, str] = {}
    for line in result.stdout.splitlines():
        match = _LS_REMOTE_LINE.fullmatch(line)
        if match is None or match[2] not in refs or match[2] in found:
            return None
        found[match[2]] = match[1]
    if any(name.endswith("^{}") and name.removesuffix("^{}") not in found for name in found):
        return None
    return found


def _remote_tag(refs: dict[str, str], tag: str) -> tuple[str | None, str | None]:
    """Return ``(tag object, peeled commit)`` of a remote tag, or ``(None, None)``."""
    raw = refs.get(f"refs/tags/{tag}")
    return raw, refs.get(f"refs/tags/{tag}^{{}}") or raw


def _effective_origin(run: CommandRunner, root: Path) -> tuple[str | None, str | None, str | None]:
    """Resolve where Git would really fetch from and push to.

    Returns ``(fetch URL, github slug, problem)``. Rewrites such as ``insteadOf``,
    ``pushInsteadOf`` and ``pushurl`` are already applied by ``git remote get-url``.
    Exactly one fetch and one push destination must exist and name one repository.
    """
    urls: list[str] = []
    for argv in (
        ["git", "remote", "get-url", "--all", "origin"],
        ["git", "remote", "get-url", "--push", "--all", "origin"],
    ):
        result = run(argv, root)
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if result.returncode != 0 or len(lines) != 1:
            return (
                None,
                None,
                "origin must have exactly one effective fetch URL and one effective push URL",
            )
        urls.append(lines[0])
    matches = [_GITHUB_REPOSITORY.fullmatch(url) for url in urls]
    if not all(matches):
        return urls[0], None, "origin is not a github.com repository"
    slugs = {match["slug"].lower() for match in matches if match}
    if len(slugs) != 1:
        return urls[0], None, "origin fetch and push URLs resolve to different repositories"
    first = matches[0]
    return urls[0], first["slug"] if first else None, None


def _live_main(run: CommandRunner, root: Path) -> str | None:
    refs = _ls_remote(run, root, ["refs/heads/main"])
    return None if refs is None else refs.get("refs/heads/main")


def _notes_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _tagger_blocker(identity: TaggerIdentity, version: ReleaseVersion) -> str:
    reason = f"tagger identity HOLD [{identity.reason.value}]"
    if identity.reason is Reason.ACCOUNT_UNVERIFIED:
        return (
            f"{reason}: the authenticated GitHub account could not be verified, so no "
            f"tagger identity can be confirmed for {version.tag}"
        )
    return (
        f"{reason}: an annotated tag for {version.tag} would not carry a verified GitHub "
        "noreply tagger; rerun with --tagger-noreply to use the authenticated account's "
        "noreply address for this command only"
    )


def _planned_operations(
    state: ReleaseState,
    version: ReleaseVersion,
    *,
    local_tag_object: str | None,
    scoped: bool,
    recover: bool,
) -> tuple[str, ...]:
    title = f"Release {version.tag}"
    release = (
        f"gh release create {version.tag} --title '{title}' "
        f"--notes-file {version.notes_path.as_posix()} --verify-tag"
    )
    tagger = " (tagger: command-scoped GitHub noreply)" if scoped else ""
    push = f"git push origin <created tag object>:refs/tags/{version.tag} (no force)"
    create = (
        f"git tag -a {version.tag} -m '{title}' <HEAD>{tagger}",
        push,
        release,
    )
    if state is ReleaseState.FRESH:
        return create
    if state is ReleaseState.REJECTED_LOCAL_TAG:
        if not recover:
            return ()
        return (
            f"git update-ref -d refs/tags/{version.tag} {local_tag_object} "
            "(compare-and-swap of the unpublished rejected local tag)",
            *create,
        )
    if state is ReleaseState.LOCAL_TAG_ONLY:
        return (f"git push origin {local_tag_object}:refs/tags/{version.tag} (no force)", release)
    if state is ReleaseState.RESUMABLE:
        return (release,)
    return ()


def build_release_plan(
    cwd: Path,
    version_value: str,
    *,
    runner: CommandRunner | None = None,
    which: Which | None = None,
    tagger_noreply: bool = False,
    recover_rejected_tag: str | None = None,
) -> ReleasePlan:
    """Inspect repository, tagger identity and GitHub state without making any changes.

    ``tagger_noreply`` resolves a command-scoped noreply tagger from the verified
    account. ``recover_rejected_tag`` is the exact object name of one inspected
    unpublished local tag the operator authorizes replacing. Both only shape the
    plan; neither mutates.
    """
    version = parse_version(version_value)
    if recover_rejected_tag is not None and not _SHA.fullmatch(recover_rejected_tag):
        raise ReleaseError("--recover-rejected-tag needs the full 40-hex tag object name")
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

    fetch_url, github_repository, origin_problem = _effective_origin(run, root)
    origin_exists = fetch_url is not None
    repository = fetch_url or str(root)
    if origin_problem is not None:
        blockers.append(origin_problem)

    # The cached remote-tracking ref can be stale, so read the live remote main.
    live_main = _live_main(run, root) if origin_exists else None
    origin_main = live_main or "unavailable"
    main_synchronized = live_main == head
    if live_main is None:
        blockers.append("unable to verify the live origin/main")
    elif not main_synchronized:
        blockers.append("HEAD must equal live origin/main")

    notes_present = (root / version.notes_path).is_file()
    notes_sha256 = _notes_digest(root / version.notes_path) if notes_present else None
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
    remote_object: str | None = None
    if origin_exists:
        remote_refs = _ls_remote(
            run,
            root,
            [f"refs/tags/{version.tag}", f"refs/tags/{version.tag}^{{}}"],
            tags=True,
        )
        if remote_refs is None:
            blockers.append(f"unable to inspect remote tag {version.tag}")
        else:
            remote_object, remote_head = _remote_tag(remote_refs, version.tag)
    remote_tag_status = "missing" if remote_head is None else "at HEAD"
    if remote_head is not None and remote_head != head:
        remote_tag_status = f"conflict ({remote_head})"
        blockers.append(f"remote tag {version.tag} does not point to HEAD")

    release_exists = False
    release_url: str | None = None
    github_release_status = "unknown"
    gh_authenticated = False
    if find_executable("gh") is None:
        blockers.append("gh executable is missing")
    else:
        auth_result = run(["gh", "auth", "status"], root)
        if auth_result.returncode != 0:
            blockers.append("gh authentication is not ready")
        elif github_repository is None:
            gh_authenticated = True
        elif not _repository_matches(run, root, github_repository):
            gh_authenticated = True
            blockers.append("the GitHub repository does not correspond to origin")
        else:
            gh_authenticated = True
            release_result = run(
                [
                    "gh",
                    "release",
                    "view",
                    version.tag,
                    "--repo",
                    github_repository,
                    "--json",
                    "tagName,url",
                ],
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
    else:
        state = ReleaseState.FRESH

    # A tag object is created or pushed only in these two states, so only then
    # does its tagger decide whether GitHub would reject the push (GH007).
    tagger: TaggerIdentity | None = None
    scoped_tagger: ScopedTagger | None = None
    local_tag: LocalTag | None = None
    recovery_authorized = False
    if state is ReleaseState.LOCAL_TAG_ONLY:
        warnings.append(
            "local tag already points to HEAD; push that tag before creating the release"
        )
    if state in {ReleaseState.FRESH, ReleaseState.LOCAL_TAG_ONLY}:
        account: GitHubAccount | None = read_github_account(run, root) if gh_authenticated else None
        if state is ReleaseState.FRESH:
            tagger, scoped_tagger = replacement_tagger(run, root, account, scoped=tagger_noreply)
            if tagger.verdict is Verdict.HOLD:
                blockers.append(_tagger_blocker(tagger, version))
        else:
            local_tag = read_local_tag(run, root, version.tag, account)
            if local_tag is None:
                tagger = TaggerIdentity(Verdict.HOLD, Reason.TAGGER_UNAVAILABLE)
                blockers.append(f"unable to inspect the tagger of local tag {version.tag}")
            else:
                tagger = local_tag.tagger
                if (
                    tagger.verdict is Verdict.HOLD
                    and tagger.reason is not Reason.TAGGER_NOT_NOREPLY
                ):
                    # An unknown account or another account's tag is never a
                    # safe replacement candidate; the operator must resolve it.
                    blockers.append(
                        f"local tag {version.tag} has tagger HOLD [{tagger.reason.value}] and is "
                        "not eligible for replacement; resolve the GitHub account or inspect "
                        "the tag manually"
                    )
                elif tagger.verdict is Verdict.HOLD:
                    state = ReleaseState.REJECTED_LOCAL_TAG
                    inspected = local_tag.object
                    if recover_rejected_tag is None:
                        blockers.append(
                            f"local tag {version.tag} (object {inspected}) is unpublished and "
                            f"its tagger is not a GitHub noreply [{tagger.reason.value}]; after "
                            f"inspecting that object, rerun with --recover-rejected-tag "
                            f"{inspected} to replace only it after compare-and-swap verification"
                        )
                    elif recover_rejected_tag != inspected:
                        blockers.append(
                            f"--recover-rejected-tag names {recover_rejected_tag} but local tag "
                            f"{version.tag} is object {inspected}; inspect it and authorize "
                            "that exact object"
                        )
                    else:
                        recovery_authorized = True
                        tagger, scoped_tagger = replacement_tagger(
                            run, root, account, scoped=tagger_noreply
                        )
                        if tagger.verdict is Verdict.HOLD:
                            blockers.append(_tagger_blocker(tagger, version))

    planned_operations = _planned_operations(
        state,
        version,
        local_tag_object=local_tag.object if local_tag else None,
        scoped=scoped_tagger is not None,
        recover=recovery_authorized,
    )
    can_create = not blockers and state in {
        ReleaseState.FRESH,
        ReleaseState.LOCAL_TAG_ONLY,
        ReleaseState.RESUMABLE,
        ReleaseState.REJECTED_LOCAL_TAG,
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
        tagger=tagger,
        local_tag_object=local_tag.object if local_tag else None,
        scoped_tagger=scoped_tagger,
        recover_rejected_tag=recover_rejected_tag,
        remote_tag_object=remote_object,
        notes_sha256=notes_sha256,
        github_repository=github_repository,
    )


def _repository_matches(run: CommandRunner, root: Path, slug: str) -> bool:
    result = run(["gh", "repo", "view", slug, "--json", "nameWithOwner"], root)
    if result.returncode != 0:
        return False
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    name = payload.get("nameWithOwner") if isinstance(payload, dict) else None
    return isinstance(name, str) and name.lower() == slug.lower()


def execute_release_plan(
    plan: ReleasePlan,
    *,
    runner: CommandRunner | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Execute a previously reviewed release plan in safe resume order.

    Every mutation is preceded by a live revalidation bound to the reviewed plan:
    branch, clean tree, exact HEAD, live remote main, notes digest, the local tag
    object and remote tag absence. A rejected unpublished local tag is replaced
    only when its exact object was authorized, by compare-and-swap, and only once.
    The pushed object is the one this command created or inspected, never a ref
    resolved later. A published tag is never deleted, rewritten or forced.
    """
    if plan.state is ReleaseState.ALREADY_RELEASED:
        return ()
    if not plan.can_create:
        raise ReleaseError("release is blocked; review the plan blockers")
    run = runner or _run
    tag = plan.version.tag
    title = f"Release {tag}"
    executed: list[tuple[str, ...]] = []
    existing = plan.local_tag_object
    resuming = plan.state is ReleaseState.RESUMABLE
    _revalidate(
        plan,
        run,
        remote_tag="head" if resuming else "absent",
        remote_object=plan.remote_tag_object,
        local=(None if plan.state is ReleaseState.FRESH else existing),
        check_local=not resuming,
    )

    pushed: str | None = existing if plan.state is ReleaseState.LOCAL_TAG_ONLY else None
    if plan.state is ReleaseState.REJECTED_LOCAL_TAG:
        if existing is None or plan.recover_rejected_tag != existing:
            raise ReleaseError("the rejected local tag object was not authorized")
        executed.append(
            _succeed(
                run,
                plan.root,
                ["git", "update-ref", "-d", f"refs/tags/{tag}", existing],
                code=HoldCode.TAG_CHANGED,
                detail=(
                    f"the local tag {tag} changed after inspection, so its compare-and-swap "
                    "deletion was refused; nothing else was modified"
                ),
            )
        )
    if plan.state in {ReleaseState.FRESH, ReleaseState.REJECTED_LOCAL_TAG}:
        argv = ["git", "tag", "-a", tag, "-m", title, plan.head]
        scoped = plan.scoped_tagger
        result = run(argv, plan.root, env=scoped.environment() if scoped else None)
        pushed = _verified_created_tag(plan, run) if result.returncode == 0 else None
        if pushed is None:
            raise ReleaseHold(
                HoldCode.TAG_FAILED,
                f"annotated tag creation for {tag} did not produce a tag at HEAD with the "
                "authenticated account's noreply tagger; nothing was pushed and Git "
                "configuration was not modified",
            )
        executed.append(tuple(argv))
    if pushed is not None:
        _revalidate(
            plan, run, remote_tag="absent", remote_object=None, local=pushed, check_local=True
        )
        # One explicit refspec: no mirror, follow-tags or configured push refs.
        argv = [
            "git",
            "-c",
            "remote.origin.mirror=false",
            "push",
            "--no-follow-tags",
            "origin",
            f"{pushed}:refs/tags/{tag}",
        ]
        result = run(argv, plan.root)
        if result.returncode != 0:
            # GitHub explains GH007 in the push output. It may also echo the
            # remote URL or an identity, so it is classified and never shown.
            if _GH007.search(result.stderr) or _GH007.search(result.stdout):
                raise ReleaseHold(
                    HoldCode.GH007_REJECTED,
                    f"GitHub rejected the push of tag object {pushed} (GH007). That object "
                    f"is unpublished and was left in place; its tagger was verified as the "
                    "account's noreply, so the rejection is not explained by the tagger. "
                    "Nothing was replaced or deleted. Inspect the object and the account's "
                    "email privacy settings, then run devxkit release plan again",
                )
            raise ReleaseHold(
                HoldCode.PUSH_FAILED,
                f"git push of {tag} failed; the tag was not published and no GitHub "
                "Release was created; rerun the same command to retry",
            )
        executed.append(tuple(argv))
    # A concurrent writer can change the remote while the tag is pushed.
    _revalidate(
        plan,
        run,
        remote_tag="head",
        remote_object=pushed or plan.remote_tag_object,
        local=pushed,
        check_local=False,
    )
    executed.append(
        _succeed(
            run,
            plan.root,
            [
                "gh",
                "release",
                "create",
                tag,
                *(["--repo", plan.github_repository] if plan.github_repository else []),
                "--title",
                title,
                "--notes-file",
                plan.version.notes_path.as_posix(),
                "--verify-tag",
            ],
            code=HoldCode.RELEASE_FAILED,
            detail=(
                f"GitHub Release creation for {tag} failed; the tag is published, so rerun "
                "the same command to create the release only"
            ),
        )
    )
    return tuple(executed)


def _succeed(
    run: CommandRunner,
    root: Path,
    argv: list[str],
    *,
    code: HoldCode,
    detail: str,
) -> tuple[str, ...]:
    result = run(argv, root)
    if result.returncode != 0:
        raise ReleaseHold(code, detail)
    return tuple(argv)


def _changed(detail: str) -> ReleaseHold:
    return ReleaseHold(
        HoldCode.STATE_CHANGED,
        f"{detail} since the plan was reviewed; nothing was modified by this check. "
        "Run devxkit release plan again",
    )


def _revalidate(
    plan: ReleasePlan,
    run: CommandRunner,
    *,
    remote_tag: str,
    remote_object: str | None,
    local: str | None,
    check_local: bool,
) -> None:
    """Fail closed unless live state still matches the reviewed plan.

    ``remote_tag`` is ``"absent"`` or ``"head"``; for ``"head"`` the remote tag
    object must equal ``remote_object`` and peel to the reviewed HEAD. ``local`` is
    the expected local tag object (``None`` means no local tag), compared only if
    ``check_local``.
    A remote can still change after this check. A non-force push refuses an
    existing tag, and ``--verify-tag`` only checks that the tag exists, so the
    target is bound by this check alone.
    """
    root, tag = plan.root, plan.version.tag
    branch = run(["git", "symbolic-ref", "--short", "-q", "HEAD"], root)
    if branch.returncode != 0 or branch.stdout.strip() != "main":
        raise _changed("the current branch is no longer main")
    status = run(["git", "status", "--porcelain"], root)
    if status.returncode != 0 or status.stdout.strip():
        raise _changed("the working tree is dirty or unreadable")
    head = run(["git", "rev-parse", "HEAD"], root)
    if head.returncode != 0 or head.stdout.strip() != plan.head:
        raise _changed("HEAD changed")
    _, slug, problem = _effective_origin(run, root)
    if (
        problem is not None
        or slug is None
        or plan.github_repository is None
        or slug.lower() != plan.github_repository.lower()
    ):
        raise _changed("the effective origin fetch or push destination")
    if _live_main(run, root) != plan.head:
        raise _changed("live origin/main no longer equals the reviewed HEAD")
    if plan.notes_sha256 is None or _notes_digest(root / plan.version.notes_path) != (
        plan.notes_sha256
    ):
        raise _changed("the reviewed release notes changed")
    refs = _ls_remote(run, root, [f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], tags=True)
    if refs is None:
        raise _changed("the remote tag could not be inspected")
    raw, peeled = _remote_tag(refs, tag)
    if (remote_tag == "absent" and raw is not None) or (
        remote_tag == "head" and (raw is None or peeled != plan.head or raw != remote_object)
    ):
        raise _changed(f"the remote tag {tag} state changed")
    if check_local:
        current = read_local_tag(run, root, tag, None)
        if (current.object if current else None) != local:
            raise _changed(f"the local tag {tag} changed")


def _verified_created_tag(plan: ReleasePlan, run: CommandRunner) -> str | None:
    """Return the object of the tag just created if it is an account-noreply tag at HEAD.

    The check runs whether or not a scoped tagger was used, because an unscoped
    tag takes the effective identity at creation time.
    """
    root, tag = plan.root, plan.version.tag
    account = read_github_account(run, root)
    created = read_local_tag(run, root, tag, account)
    peeled = run(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{}}"], root)
    if (
        created is None
        or created.tagger.reason is not Reason.ACCOUNT_NOREPLY
        or peeled.returncode != 0
        or peeled.stdout.strip() != plan.head
    ):
        return None
    return created.object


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
    tagger = "not applicable (no tag object is created or pushed)"
    sources = "none"
    if plan.tagger is not None:
        tagger = f"{plan.tagger.verdict.value} ({plan.tagger.reason.value})"
        origin = [f"{key}={scope}" for key, scope in plan.tagger.config_scopes.items()]
        origin.extend(plan.tagger.environment_keys)
        sources = ", ".join(origin) or "none"
    return (
        "Release plan\n\n"
        # Origin URLs can embed a token; show the destination only.
        f"Repository: {_USERINFO.sub('', plan.repository)}\n"
        f"Current branch: {plan.branch}\n"
        f"Working tree: {plan.working_tree}\n"
        f"HEAD: {plan.head}\n"
        f"origin/main (live): {plan.origin_main}\n"
        f"Main synchronized: {'YES' if plan.main_synchronized else 'NO'}\n"
        f"Version: {plan.version.value}\n"
        f"Tag: {plan.version.tag}\n"
        f"Previous tag: {plan.previous_tag or 'none'}\n"
        f"Local tag status: {plan.local_tag_status}\n"
        f"Remote tag status: {plan.remote_tag_status}\n"
        f"GitHub Release status: {github_release}\n"
        f"Release notes: {plan.version.notes_path.as_posix()}\n"
        f"Release notes present: {'YES' if plan.release_notes_present else 'NO'}\n"
        f"Release state: {plan.state.value}\n"
        f"Tagger identity: {tagger}\n"
        f"Tagger identity sources: {sources}\n"
        f"Inspected local tag object: {plan.local_tag_object or 'none'}\n"
        f"Tag recovery authorization: {plan.recover_rejected_tag or 'NO'} "
        "(replaces only that exact unpublished local tag object, never a published tag)\n\n"
        f"Blockers:\n{blockers}\n\n"
        f"Warnings:\n{warnings}\n\n"
        f"Can create: {'YES' if plan.can_create else 'NO'}\n\n"
        f"Planned operations:\n{operations}\n"
    )
