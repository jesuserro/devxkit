"""Load and validate the context pack manifest JSON Schema."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

CONTEXT_SCHEMA_FILENAME = "context.schema.v1.json"


def context_schema_path() -> Path:
    return Path(__file__).resolve().parent / "schemas" / CONTEXT_SCHEMA_FILENAME


@lru_cache
def load_context_schema() -> dict[str, Any]:
    return json.loads(context_schema_path().read_text(encoding="utf-8"))


def validate_context_manifest(manifest: dict[str, Any]) -> None:
    """Validate a parsed context.json payload against the v1 schema."""
    import jsonschema

    jsonschema.validate(instance=manifest, schema=load_context_schema())
