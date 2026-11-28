from pathlib import Path

from devxkit.agent.pr_body import (
    analyze_pr_body,
    effective_pr_body,
    should_preserve_pr_body,
    write_pr_body_file,
)
from devxkit.agent.templates import render_pr_body


def _valid_pr_body(issue_number: int = 123) -> str:
    return f"""## Summary

Implement slice scope for issue #{issue_number}.

## Implementation Report

### Changes
- Updated validation.

### Tests
- Added tests.

### Validation
make test-ci
"""


def test_analyze_pr_body_ready_when_filled(tmp_path: Path) -> None:
    status = analyze_pr_body(_valid_pr_body(), 123, root=tmp_path)

    assert status.ready
    assert not status.issues
    assert status.will_append_close_marker


def test_analyze_pr_body_detects_generated_template(tmp_path: Path) -> None:
    status = analyze_pr_body(render_pr_body(tmp_path, 123), 123, root=tmp_path)

    assert not status.ready
    assert any("template" in issue for issue in status.issues)
    assert status.has_close_marker


def test_analyze_pr_body_detects_empty_summary(tmp_path: Path) -> None:
    status = analyze_pr_body("## Summary\n\n", 123, root=tmp_path)

    assert not status.ready
    assert "summary section is empty" in status.issues


def test_effective_pr_body_does_not_duplicate_existing_close_marker() -> None:
    body = "## Summary\n\nCloses #123.\n"

    assert effective_pr_body(body, 123) == body


def test_should_preserve_pr_body_missing_or_empty(tmp_path: Path) -> None:
    template = render_pr_body(tmp_path, 123)

    assert should_preserve_pr_body("", template) is False
    assert should_preserve_pr_body("   \n", template) is False


def test_should_preserve_pr_body_template_is_not_preserved(tmp_path: Path) -> None:
    template = render_pr_body(tmp_path, 123)

    assert should_preserve_pr_body(template, template) is False


def test_should_preserve_pr_body_edited_content(tmp_path: Path) -> None:
    template = render_pr_body(tmp_path, 123)
    edited = template.replace("### Changes\n-", "### Changes\n- HAND EDITED")

    assert should_preserve_pr_body(edited, template) is True


def test_write_pr_body_file_creates_missing(tmp_path: Path) -> None:
    path = tmp_path / "pr-body.md"
    template = render_pr_body(tmp_path, 77)

    result = write_pr_body_file(path, template)

    assert result.written is True
    assert result.preserved is False
    assert path.read_text(encoding="utf-8") == template


def test_write_pr_body_file_regenerates_empty(tmp_path: Path) -> None:
    path = tmp_path / "pr-body.md"
    path.write_text("\n", encoding="utf-8")
    template = render_pr_body(tmp_path, 77)

    result = write_pr_body_file(path, template)

    assert result.written is True
    assert path.read_text(encoding="utf-8") == template


def test_write_pr_body_file_preserves_edited(tmp_path: Path) -> None:
    path = tmp_path / "pr-body.md"
    edited = "## Summary\n\nHAND EDITED BODY\n"
    path.write_text(edited, encoding="utf-8")
    template = render_pr_body(tmp_path, 77)

    result = write_pr_body_file(path, template)

    assert result.preserved is True
    assert result.written is False
    assert "--force-pr-body" in (result.message or "")
    assert path.read_text(encoding="utf-8") == edited


def test_write_pr_body_file_force_overwrites_edited(tmp_path: Path) -> None:
    path = tmp_path / "pr-body.md"
    edited = "## Summary\n\nHAND EDITED BODY\n"
    path.write_text(edited, encoding="utf-8")
    template = render_pr_body(tmp_path, 77)

    result = write_pr_body_file(path, template, force=True)

    assert result.forced is True
    assert path.read_text(encoding="utf-8") == template
    assert "Regenerated pr-body.md" in (result.message or "")
