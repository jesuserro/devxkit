from pathlib import Path

from devxkit.db.write import write_snapshot_files


def test_atomic_writer_replaces_targets_and_removes_temporary_files(tmp_path: Path) -> None:
    target = tmp_path / "snapshot.json"
    target.write_text("old", encoding="utf-8")

    written = write_snapshot_files(
        tmp_path,
        {
            "snapshot.json": "new-json\n",
            "snapshot.md": "new-markdown\n",
            "erd.mmd": "erDiagram\n",
        },
    )

    assert target.read_text(encoding="utf-8") == "new-json\n"
    assert [path.name for path in written] == ["snapshot.json", "snapshot.md", "erd.mmd"]
    assert list(tmp_path.glob(".devxkit-*.tmp")) == []


def test_atomic_writer_removes_obsolete_files_after_replacement(tmp_path: Path) -> None:
    obsolete = tmp_path / "issues.md"
    obsolete.write_text("stale\n", encoding="utf-8")

    written = write_snapshot_files(
        tmp_path,
        {"snapshot.json": "{}\n"},
        remove=("issues.md",),
    )

    assert written == (tmp_path / "snapshot.json",)
    assert not obsolete.exists()
