"""Unit tests for shared CLI JSON rendering (ADR 0013)."""

from __future__ import annotations

import json

import pytest

from devxkit.output import render_json


def test_render_json_preserves_unicode_and_indent() -> None:
    rendered = render_json({"msg": "café — 日本語"})
    assert rendered.endswith("\n")
    assert not rendered.endswith("\n\n")
    assert '  "msg":' in rendered
    assert "café" in rendered
    assert "日本語" in rendered
    assert "\\u" not in rendered
    assert json.loads(rendered) == {"msg": "café — 日本語"}


def test_render_json_sort_keys_optional() -> None:
    unsorted = render_json({"z": 1, "a": 2})
    sorted_out = render_json({"z": 1, "a": 2}, sort_keys=True)
    assert '"a"' in unsorted and '"z"' in unsorted
    assert sorted_out.index('"a"') < sorted_out.index('"z"')


def test_render_json_rejects_non_serializable() -> None:
    with pytest.raises(TypeError):
        render_json({"path": object()})
