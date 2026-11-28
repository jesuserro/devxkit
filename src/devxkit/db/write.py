"""Atomic filesystem writes for rendered snapshot artifacts."""

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path


def write_snapshot_files(
    output_dir: Path,
    files: Mapping[str, str],
    *,
    remove: tuple[str, ...] = (),
) -> tuple[Path, ...]:
    """Stage every artifact, replace finals, then remove obsolete outputs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, Path]] = []
    try:
        for filename, content in files.items():
            target = output_dir / filename
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=output_dir,
                prefix=".devxkit-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
                staged.append((Path(handle.name), target))
        for temporary, target in staged:
            temporary.replace(target)
        for filename in remove:
            (output_dir / filename).unlink(missing_ok=True)
        return tuple(target for _, target in staged)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
