from devxkit.gitnexus.analyze_output import (
    parse_gitnexus_output,
    render_default,
    render_verbose,
)

SAMPLE_SUCCESS_OUTPUT = """
  GitNexus Analyzer

  Skipped 7 large files (>512KB, likely generated/vendored)
  - vendor/foo.ts
  - vendor/bar.ts
  - vendor/baz.ts
  ...and 4 more (set GITNEXUS_VERBOSE=1 to list them all)
  Set GITNEXUS_MAX_FILE_SIZE=<KB> to include files above the default cap.

  Repository indexed successfully (42.3s)

  3,247 nodes | 3,771 edges | 12 clusters | 60 flows
  /home/example/store-etl

  Warning: full-text/BM25 search is disabled — the LadybugDB FTS extension was unavailable.
"""

SAMPLE_ALREADY_UP_TO_DATE_OUTPUT = """
  GitNexus Analyzer

  Already up to date
"""


def test_parse_success_summary() -> None:
    summary = parse_gitnexus_output(SAMPLE_SUCCESS_OUTPUT)

    assert summary.parsed is True
    assert summary.already_up_to_date is False
    assert summary.duration_s == "42.3"
    assert summary.nodes == "3,247"
    assert summary.edges == "3,771"
    assert summary.clusters == "12"
    assert summary.flows == "60"
    assert summary.path == "/home/example/store-etl"
    assert summary.skipped_large_count == 7
    assert summary.skipped_paths == ["vendor/foo.ts", "vendor/bar.ts", "vendor/baz.ts"]


def test_default_compacts_skipped_large_files() -> None:
    summary = parse_gitnexus_output(SAMPLE_SUCCESS_OUTPUT)
    lines = render_default(summary)

    assert "WARN  skipped large files: 7 (use --verbose to list)" in lines
    assert not any("vendor/foo.ts" in line for line in lines)
    assert "OK    repository indexed" in lines
    assert "      nodes: 3,247" in lines
    assert "      duration: 42.3s" in lines
    assert any("Warning: full-text/BM25" in line for line in lines)


def test_verbose_shows_skipped_paths_and_hints() -> None:
    summary = parse_gitnexus_output(SAMPLE_SUCCESS_OUTPUT)
    lines = render_verbose(summary)

    assert "      skipped: vendor/foo.ts" in lines
    assert any("GITNEXUS_VERBOSE=1" in line for line in lines)
    assert any("GITNEXUS_MAX_FILE_SIZE" in line for line in lines)
    assert "WARN  skipped large files: 7 (use --verbose to list)" in lines


def test_parse_failure_on_empty_output() -> None:
    summary = parse_gitnexus_output("progress noise only\n\x1b[2K\rIndexing...")

    assert summary.parsed is False
    assert render_default(summary)[0] == "STEP  analyzing repository with GitNexus"


def test_parse_collects_informative_lines_without_success_block() -> None:
    text = "  Note: --embedding-* flags only apply when --embeddings is also passed\n"
    summary = parse_gitnexus_output(text)

    assert summary.parsed is False
    assert summary.informative_lines == [
        "Note: --embedding-* flags only apply when --embeddings is also passed"
    ]


def test_parse_already_up_to_date() -> None:
    summary = parse_gitnexus_output(SAMPLE_ALREADY_UP_TO_DATE_OUTPUT)

    assert summary.parsed is True
    assert summary.already_up_to_date is True


def test_default_already_up_to_date_without_fallback() -> None:
    summary = parse_gitnexus_output(SAMPLE_ALREADY_UP_TO_DATE_OUTPUT)
    lines = render_default(summary)

    assert lines == [
        "STEP  analyzing repository with GitNexus",
        "OK    repository already up to date",
    ]


def test_verbose_already_up_to_date_without_fallback() -> None:
    summary = parse_gitnexus_output(SAMPLE_ALREADY_UP_TO_DATE_OUTPUT)
    lines = render_verbose(summary)

    assert lines == [
        "STEP  analyzing repository with GitNexus",
        "OK    repository already up to date",
        "      info: GitNexus reported no index changes",
    ]
