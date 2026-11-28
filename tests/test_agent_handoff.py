from pathlib import Path

import pytest

from devxkit.agent.handoff import HandoffError, infer_title, parse_handoff

HANDOFF = """Title: Add OpenLibrary ingestion source

[TECHNICAL BRIEF]

## Goal
Ingest OpenLibrary data.

[DIRECTOR CONTRACT]

## Scope
One vertical slice.

[IMPLEMENTER HANDOFF]

## Base branch
dev

## Required work
Build the slice.

[ACCEPTANCE CRITERIA]

- [ ] Data is ingested.

[STOP CONDITIONS]

- Stop if credentials are required.
"""

HEADING_HANDOFF = """Title: Heading form slice

## TECHNICAL BRIEF

Brief via heading.

## DIRECTOR CONTRACT

Contract via heading.

### IMPLEMENTER HANDOFF

Handoff via h3.

## acceptance criteria

Acceptance via mixed case heading.

#### STOP CONDITIONS

Stop via h4.
"""


def test_parses_title_from_title_field() -> None:
    parsed = parse_handoff(HANDOFF)

    assert parsed.title == "Add OpenLibrary ingestion source"
    assert "One vertical slice" in parsed.director_contract


def test_infers_title_from_h1() -> None:
    body = HANDOFF.replace("Title: Add OpenLibrary ingestion source", "# Add library ingest")

    assert infer_title(body) == "Add library ingest"


def test_fails_when_title_is_not_reliable() -> None:
    body = """
[TECHNICAL BRIEF]
x

[DIRECTOR CONTRACT]
x

[IMPLEMENTER HANDOFF]
x

[ACCEPTANCE CRITERIA]
x

[STOP CONDITIONS]
x
"""

    with pytest.raises(HandoffError, match="unable to infer issue title"):
        parse_handoff(body)


def test_requires_minimum_sections() -> None:
    with pytest.raises(HandoffError, match="STOP CONDITIONS"):
        parse_handoff(HANDOFF.replace("[STOP CONDITIONS]", "[OTHER]"))


def test_parses_required_skills_block() -> None:
    body = HANDOFF + "\nRequired skills:\n- devxkit-agent-flow\n- devxkit-safe-stash\n"
    parsed = parse_handoff(body)

    assert parsed.required_skills == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_parses_official_required_skills_inside_technical_brief() -> None:
    skills_block = "\n\nRequired skills:\n- devxkit-agent-flow\n- devxkit-safe-stash"
    body = HANDOFF.replace(
        "## Goal\nIngest OpenLibrary data.", f"## Goal\nIngest OpenLibrary data.{skills_block}"
    )
    parsed = parse_handoff(body)

    assert parsed.required_skills == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_parses_required_skills_from_official_template_fixture() -> None:
    template_path = (
        Path(__file__).resolve().parents[1] / "assets" / "handoffs" / "devxkit-agent-slice.md"
    )
    body = template_path.read_text(encoding="utf-8")
    # Template uses placeholder ids; swap for a minimal valid handoff body.
    body = body.replace(
        "Title: [Short issue title — or pass --title on CLI]",
        "Title: Template fixture slice",
    )
    parsed = parse_handoff(body, title="Template fixture slice")

    assert parsed.required_skills == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_required_skills_block_deduplicates_on_parse() -> None:
    body = (
        HANDOFF
        + "\nRequired skills:\n- devxkit-agent-flow\n- devxkit-agent-flow\n- devxkit-safe-stash\n"
    )
    parsed = parse_handoff(body)

    assert parsed.required_skills == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_handoff_without_required_skills_block_is_valid() -> None:
    parsed = parse_handoff(HANDOFF)

    assert parsed.required_skills == ()


def test_accepts_trailing_whitespace_on_canonical_bracket_line() -> None:
    body = HANDOFF.replace("[TECHNICAL BRIEF]", "[TECHNICAL BRIEF]   ")

    parsed = parse_handoff(body)

    assert "Ingest OpenLibrary data" in parsed.technical_brief


def test_accepts_lowercase_bracket_markers() -> None:
    body = HANDOFF
    for marker in (
        "[TECHNICAL BRIEF]",
        "[DIRECTOR CONTRACT]",
        "[IMPLEMENTER HANDOFF]",
        "[ACCEPTANCE CRITERIA]",
        "[STOP CONDITIONS]",
    ):
        body = body.replace(marker, marker.lower())

    parsed = parse_handoff(body)

    assert parsed.title == "Add OpenLibrary ingestion source"
    assert "One vertical slice" in parsed.director_contract
    assert "Stop if credentials" in parsed.stop_conditions


def test_accepts_mixed_case_bracket_marker() -> None:
    body = HANDOFF.replace("[TECHNICAL BRIEF]", "[Technical Brief]")

    parsed = parse_handoff(body)

    assert "Ingest OpenLibrary data" in parsed.technical_brief


def test_accepts_markdown_heading_delimiters() -> None:
    parsed = parse_handoff(HEADING_HANDOFF)

    assert parsed.technical_brief == "Brief via heading."
    assert parsed.director_contract == "Contract via heading."
    assert parsed.implementer_handoff == "Handoff via h3."
    assert parsed.acceptance_criteria == "Acceptance via mixed case heading."
    assert parsed.stop_conditions == "Stop via h4."


def test_accepts_h2_technical_brief_alone_among_brackets() -> None:
    body = HANDOFF.replace("[TECHNICAL BRIEF]", "## TECHNICAL BRIEF")

    parsed = parse_handoff(body)

    assert "Ingest OpenLibrary data" in parsed.technical_brief


def test_rejects_empty_section() -> None:
    body = HANDOFF.replace(
        "[TECHNICAL BRIEF]\n\n## Goal\nIngest OpenLibrary data.\n",
        "[TECHNICAL BRIEF]\n\n",
    )

    with pytest.raises(HandoffError, match="handoff section is empty: \\[TECHNICAL BRIEF\\]"):
        parse_handoff(body)


def test_rejects_duplicate_bracket_and_heading() -> None:
    body = HANDOFF.replace(
        "[TECHNICAL BRIEF]\n\n## Goal\nIngest OpenLibrary data.\n",
        "[TECHNICAL BRIEF]\n\ncontenido A\n\n## TECHNICAL BRIEF\n\ncontenido B\n",
    )

    with pytest.raises(HandoffError, match="handoff section is ambiguous: \\[TECHNICAL BRIEF\\]"):
        parse_handoff(body)


def test_rejects_two_equivalent_headings() -> None:
    body = """Title: Dup headings

## TECHNICAL BRIEF

first

## technical brief

second

[DIRECTOR CONTRACT]
x

[IMPLEMENTER HANDOFF]
x

[ACCEPTANCE CRITERIA]
x

[STOP CONDITIONS]
x
"""

    with pytest.raises(HandoffError, match="ambiguous"):
        parse_handoff(body)


def test_rejects_near_miss_heading_not_on_allowlist() -> None:
    body = HANDOFF.replace("[TECHNICAL BRIEF]", "## Brief")

    with pytest.raises(
        HandoffError, match="missing required section\\(s\\): \\[TECHNICAL BRIEF\\]"
    ):
        parse_handoff(body)


def test_prose_section_name_is_not_a_delimiter() -> None:
    body = HANDOFF.replace(
        "[TECHNICAL BRIEF]\n\n## Goal\nIngest OpenLibrary data.\n",
        "See TECHNICAL BRIEF below for details.\n\n"
        "[TECHNICAL BRIEF]\n\n## Goal\nIngest OpenLibrary data.\n",
    )

    parsed = parse_handoff(body)

    assert "Ingest OpenLibrary data" in parsed.technical_brief
    assert "See TECHNICAL BRIEF below" not in parsed.technical_brief


def test_inline_bracket_in_prose_is_not_a_delimiter() -> None:
    body = """Title: Inline prose

See [TECHNICAL BRIEF] below.

[TECHNICAL BRIEF]
real brief

[DIRECTOR CONTRACT]
x

[IMPLEMENTER HANDOFF]
x

[ACCEPTANCE CRITERIA]
x

[STOP CONDITIONS]
x
"""

    parsed = parse_handoff(body)

    assert parsed.technical_brief == "real brief"


def test_missing_section_error_lists_accepted_forms() -> None:
    with pytest.raises(HandoffError, match="Also accepted:") as exc_info:
        parse_handoff(HANDOFF.replace("[STOP CONDITIONS]", "[OTHER]"))

    message = str(exc_info.value)
    assert "[stop conditions]" in message
    assert "## STOP CONDITIONS" in message


def test_infers_title_skipping_section_headings() -> None:
    body = HEADING_HANDOFF.replace("Title: Heading form slice", "# Concrete feature title")

    assert infer_title(body) == "Concrete feature title"
    parsed = parse_handoff(body)
    assert parsed.title == "Concrete feature title"
