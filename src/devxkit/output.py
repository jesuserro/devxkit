"""Shared machine-readable CLI output helpers (ADR 0013)."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

JSON_OUTPUT_OPTION = Annotated[
    bool,
    typer.Option(
        "--json",
        help="Emit machine-readable JSON on stdout.",
    ),
]


def render_json(payload: object, *, sort_keys: bool = False) -> str:
    """Serialize ``payload`` as a single public JSON document for CLI stdout.

    Contract (ADR 0013):
    - indent=2
    - ensure_ascii=False (Unicode preserved)
    - exactly one trailing newline
    - no ANSI / human prefixes (callers must print only this string on stdout)
    """
    return (
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            sort_keys=sort_keys,
        )
        + "\n"
    )


def echo_json(payload: object, *, sort_keys: bool = False) -> None:
    """Write ``render_json(payload)`` to stdout without an extra Typer newline."""
    typer.echo(render_json(payload, sort_keys=sort_keys), nl=False)


# Re-export for type checkers / call sites that annotate payloads loosely.
JsonPayload = dict[str, Any]
