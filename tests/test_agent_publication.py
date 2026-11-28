from pathlib import Path

import pytest

from devxkit.agent.delivery_pack import DELIVERY_PACK_MARKER_V1
from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.publication import PublicationError, publish_delivery_pack

ISSUE = 176
BRANCH = "feature/176-dil-enforce-draft-pr"
HEAD = "b" * 40


def _prepare(root: Path) -> Path:
    run_dir = root / ".agent-runs" / str(ISSUE)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=ISSUE,
            issue_title="Enforce Draft publication",
            issue_url=f"https://github.com/example/repo/issues/{ISSUE}",
            base_branch="main",
            target_branch=BRANCH,
            status="prepared",
            created_by="test",
        ),
    )
    pack = run_dir / "delivery-pack.md"
    pack.write_text(
        f"{DELIVERY_PACK_MARKER_V1}\n"
        "# IMPLEMENTER DELIVERY PACK v1\n\n"
        "STATUS: IMPLEMENTER_STOP\n"
        f"HEAD: {HEAD}\n"
        f"BRANCH: {BRANCH}\n",
        encoding="utf-8",
    )
    return pack


def _stub_identity(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr("devxkit.agent.publication.github.git_root", lambda _cwd: root)
    monkeypatch.setattr("devxkit.agent.publication.github.current_branch", lambda _cwd: BRANCH)
    monkeypatch.setattr("devxkit.agent.publication.github.current_head", lambda _cwd: HEAD)
    monkeypatch.setattr(
        "devxkit.agent.publication.github.find_open_pr_for_branch", lambda _cwd, _branch: 77
    )
    monkeypatch.setattr(
        "devxkit.agent.publication.github.view_pr_publication",
        lambda _cwd, _number: {
            "number": 77,
            "url": "https://github.com/example/repo/pull/77",
            "state": "OPEN",
            "isDraft": True,
            "headRefName": BRANCH,
            "headRefOid": HEAD,
            "baseRefName": "main",
        },
    )


def test_publish_delivery_pack_creates_when_none_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pack = _prepare(tmp_path)
    _stub_identity(monkeypatch, tmp_path)
    comments: list[dict] = []
    monkeypatch.setattr(
        "devxkit.agent.publication.github.list_all_pr_issue_comments",
        lambda _cwd, _number: comments,
    )

    def create(_cwd: Path, *, pr_number: int, body: str) -> int:
        assert pr_number == 77
        comments.append({"id": 501, "body": body})
        return 501

    monkeypatch.setattr("devxkit.agent.publication.github.create_pr_issue_comment", create)
    monkeypatch.setattr(
        "devxkit.agent.publication.github.update_issue_comment",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must create")),
    )

    result = publish_delivery_pack(tmp_path, ISSUE, pack)

    assert result.comment_id == 501
    assert result.action == "created"
    assert result.status == "IMPLEMENTER_STOP"
    assert comments[0]["body"].count(DELIVERY_PACK_MARKER_V1) == 1


def test_publish_delivery_pack_updates_exact_existing_comment_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pack = _prepare(tmp_path)
    _stub_identity(monkeypatch, tmp_path)
    comments = [{"id": 412, "body": pack.read_text(encoding="utf-8")}]
    updated: list[int] = []
    monkeypatch.setattr(
        "devxkit.agent.publication.github.list_all_pr_issue_comments",
        lambda _cwd, _number: comments,
    )
    monkeypatch.setattr(
        "devxkit.agent.publication.github.create_pr_issue_comment",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must update")),
    )

    def update(_cwd: Path, *, comment_id: int, body: str) -> int:
        updated.append(comment_id)
        comments[0] = {"id": comment_id, "body": body}
        return comment_id

    monkeypatch.setattr("devxkit.agent.publication.github.update_issue_comment", update)

    first = publish_delivery_pack(tmp_path, ISSUE, pack)
    second = publish_delivery_pack(tmp_path, ISSUE, pack)

    assert first.comment_id == second.comment_id == 412
    assert first.action == second.action == "updated"
    assert updated == [412, 412]
    assert len(comments) == 1


def test_publish_delivery_pack_refuses_duplicate_canonical_comments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pack = _prepare(tmp_path)
    _stub_identity(monkeypatch, tmp_path)
    body = pack.read_text(encoding="utf-8")
    monkeypatch.setattr(
        "devxkit.agent.publication.github.list_all_pr_issue_comments",
        lambda _cwd, _number: [{"id": 29, "body": body}, {"id": 11, "body": body}],
    )

    with pytest.raises(PublicationError, match=r"comment IDs: 11, 29"):
        publish_delivery_pack(tmp_path, ISSUE, pack)


def test_publish_delivery_pack_refuses_remote_head_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pack = _prepare(tmp_path)
    _stub_identity(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.publication.github.view_pr_publication",
        lambda _cwd, _number: {
            "number": 77,
            "state": "OPEN",
            "isDraft": True,
            "headRefName": BRANCH,
            "headRefOid": "c" * 40,
            "baseRefName": "main",
        },
    )
    monkeypatch.setattr(
        "devxkit.agent.publication.github.list_all_pr_issue_comments",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must fail before comments")),
    )

    with pytest.raises(PublicationError, match="remote PR HEAD"):
        publish_delivery_pack(tmp_path, ISSUE, pack)


def test_publish_delivery_pack_requires_exactly_one_marker(tmp_path: Path) -> None:
    pack = _prepare(tmp_path)
    pack.write_text(
        pack.read_text(encoding="utf-8") + DELIVERY_PACK_MARKER_V1 + "\n",
        encoding="utf-8",
    )

    with pytest.raises(PublicationError, match="exactly one canonical marker"):
        publish_delivery_pack(tmp_path, ISSUE, pack)
