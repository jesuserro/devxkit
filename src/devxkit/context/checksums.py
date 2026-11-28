"""Deterministic SHA-256 checksums for context pack files."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .models import CONTEXT_MANIFEST_FILENAME


def sha256_digest(content: str) -> str:
    return f"sha256:{hashlib.sha256(content.encode('utf-8')).hexdigest()}"


def build_pack_checksums(
    manifest_files: tuple[str, ...],
    *,
    top_files: dict[str, str],
    db_files: dict[str, str],
) -> dict[str, str]:
    """Hash rendered pack contents; exclude context.json to avoid self-referential hashing."""
    checksums: dict[str, str] = {}
    for path in manifest_files:
        if path == CONTEXT_MANIFEST_FILENAME:
            continue
        content = db_files[path.removeprefix("db/")] if path.startswith("db/") else top_files[path]
        checksums[path] = sha256_digest(content)
    return dict(sorted(checksums.items()))


def verify_pack_checksums(output_dir: Path, manifest: dict[str, object]) -> None:
    """Verify on-disk pack files against manifest checksums."""
    checksums = manifest.get("checksums")
    if not isinstance(checksums, dict):
        raise ValueError("checksums must be an object")

    for relative, expected in checksums.items():
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise ValueError("invalid checksum entry")
        actual = sha256_digest((output_dir / relative).read_text(encoding="utf-8"))
        if actual != expected:
            raise ValueError(f"checksum mismatch for {relative}")
