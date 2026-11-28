"""Context pack orchestration with optional, non-fatal DB introspection."""

import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from devxkit.db.config import ConfigError, load_project_db_config, resolve_database_dsn
from devxkit.db.introspect import DatabaseIntrospectionError, introspect_database
from devxkit.db.render_issues import render_issues as render_db_issues
from devxkit.db.render_json import render_json
from devxkit.db.render_markdown import render_markdown
from devxkit.db.render_mermaid import render_mermaid
from devxkit.db.write import write_snapshot_files
from devxkit.paths import DotfilesRootError, resolve_profile_script
from devxkit.project_capabilities import (
    CapabilityResult,
    capability_is_detected,
    detect_capabilities,
    list_canonical_db_doc_files,
    primary_capability_results,
)

from .checksums import build_pack_checksums
from .config import load_context_config
from .inspect_config import inspect_config
from .inspect_docker import inspect_docker
from .inspect_fastapi import inspect_fastapi
from .inspect_make import inspect_make
from .inspect_python import inspect_python
from .inspect_repo import inspect_repo
from .inspect_structure import inspect_structure_result
from .inspect_tests import inspect_tests
from .models import ContextBuildResult, ContextConfig
from .pack_stability import stabilize_capabilities_for_context_pack
from .render_agent import render_agent
from .render_commands import render_commands
from .render_manifest import (
    pack_features,
    pack_file_names,
    relative_output_dir,
    render_context_json,
)
from .render_readme import render_db_readme, render_issues, render_readme

PROFILE_LINE = re.compile(r"^Profile: (home|office)$", re.MULTILINE)
DB_FILENAMES = ("snapshot.json", "snapshot.md", "erd.mmd", "issues.md")


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def detect_active_profile() -> str | None:
    """Capture only the canonical, allow-listed profile value."""
    try:
        root, script = resolve_profile_script("profile-current.sh")
        result = subprocess.run(
            [str(script)],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (DotfilesRootError, OSError, subprocess.SubprocessError):
        return None
    match = PROFILE_LINE.search(result.stdout) if result.returncode == 0 else None
    return match.group(1) if match else None


def _capability_pointers(
    capabilities: list[CapabilityResult],
    generated_files: dict[str, str],
) -> tuple[str, ...]:
    pointers: list[str] = []
    labels = {result.label: result for result in capabilities}
    fastapi = labels.get("FastAPI")
    docker = labels.get("Docker Compose")
    db_docs = labels.get("DB docs")

    if "fastapi.md" in generated_files:
        if fastapi is not None and capability_is_detected(fastapi):
            pointers.append("See `fastapi.md` for FastAPI static signals")
        else:
            pointers.append("See `fastapi.md` for FastAPI detection notes")

    if "docker.md" in generated_files:
        if docker is not None and capability_is_detected(docker):
            pointers.append("See `docker.md` for Docker Compose files and services")
        else:
            pointers.append("See `docker.md` for Docker static detection notes")

    if db_docs is not None and capability_is_detected(db_docs):
        pointers.append("Canonical DB docs are under `docs/db/`; see `db/README.md`")
    return tuple(pointers)


def _package_canonical_db_docs(
    project_root: Path,
    canonical_db_docs: tuple[str, ...],
) -> dict[str, str]:
    """Read committed docs/db artifacts for inclusion in the context pack."""
    packaged: dict[str, str] = {}
    for relative_path in canonical_db_docs:
        filename = Path(relative_path).name
        if filename not in DB_FILENAMES:
            continue
        packaged[filename] = (project_root / relative_path).read_text(encoding="utf-8")
    return packaged


def _build_database_context(
    config: ContextConfig,
    generated_at: str,
    *,
    canonical_db_docs: tuple[str, ...],
    skip_live_db: bool = False,
) -> tuple[dict[str, str], str, str | None, str]:
    has_canonical = bool(canonical_db_docs)

    if skip_live_db:
        if has_canonical:
            packaged = _package_canonical_db_docs(config.project_root, canonical_db_docs)
            note = "Live DB snapshot skipped: canonical docs under `docs/db/` were packaged."
            return (
                packaged,
                render_db_readme(
                    canonical_docs=canonical_db_docs,
                    generated_files=tuple(sorted(packaged.keys())),
                    status_note=note,
                ),
                None,
                "canonical-docs",
            )
        note = (
            "Live DB snapshot skipped: DB docs are supplied via `devxkit db snapshot` "
            "or `devxkit context refresh`."
        )
        return (
            {},
            render_db_readme(status_note=note),
            "DB snapshot skipped: live introspection disabled for this build",
            "skipped",
        )

    if not config.include_db:
        note = (
            "Live DB snapshot skipped: disabled by [context].include_db."
            if not has_canonical
            else (
                "Live DB snapshot skipped: disabled by [context].include_db; "
                "canonical docs are available under `docs/db/`."
            )
        )
        return (
            {},
            render_db_readme(canonical_docs=canonical_db_docs, status_note=note),
            None if has_canonical else "DB snapshot skipped: disabled by [context].include_db",
            "canonical-docs" if has_canonical else "skipped",
        )
    if config.project_config is None:
        note = "Live DB snapshot skipped: `.project.toml` is missing."
        return (
            {},
            render_db_readme(canonical_docs=canonical_db_docs, status_note=note),
            None if has_canonical else "DB snapshot skipped: .project.toml is missing",
            "canonical-docs" if has_canonical else "skipped",
        )
    if not config.has_db_config:
        note = (
            "Live DB snapshot skipped: `[db]` configuration is missing."
            if not has_canonical
            else (
                "Live DB snapshot skipped: `[db]` is missing; "
                "canonical docs are available under `docs/db/`."
            )
        )
        return (
            {},
            render_db_readme(canonical_docs=canonical_db_docs, status_note=note),
            None if has_canonical else "DB snapshot skipped: [db] configuration is missing",
            "canonical-docs" if has_canonical else "skipped",
        )

    try:
        db_config = load_project_db_config(config.project_config)
        dsn = resolve_database_dsn(db_config)
        snapshot = introspect_database(
            dsn=dsn,
            config=db_config,
            project_name=config.project_name,
            generated_at=generated_at,
        )
    except ConfigError as error:
        if has_canonical:
            note = (
                "Live DB snapshot skipped: database URL is not configured in the environment. "
                "Canonical docs are available under `docs/db/`."
            )
            return (
                {},
                render_db_readme(canonical_docs=canonical_db_docs, status_note=note),
                None,
                "canonical-docs",
            )
        warning = f"DB snapshot skipped: {error}"
        snapshot_hint = (
            "Run `devxkit db snapshot` with a safe local DATABASE_URL, "
            "then `devxkit context build`."
        )
        return (
            {},
            render_db_readme(status_note=f"{warning} {snapshot_hint}"),
            warning,
            "skipped",
        )
    except DatabaseIntrospectionError:
        if has_canonical:
            note = (
                "Live DB snapshot failed: database connection or introspection failed. "
                "Canonical docs are available under `docs/db/`."
            )
            return (
                {},
                render_db_readme(canonical_docs=canonical_db_docs, status_note=note),
                "DB snapshot failed: database connection or introspection failed",
                "canonical-docs",
            )
        warning = "DB snapshot failed: database connection or introspection failed"
        return (
            {},
            render_db_readme(status_note=warning),
            warning,
            "failed",
        )

    rendered = {
        "snapshot.json": render_json(snapshot),
        "snapshot.md": render_markdown(snapshot),
        "erd.mmd": render_mermaid(snapshot),
        "issues.md": render_db_issues(snapshot),
    }
    status_note = "Live database snapshot generated into this directory."
    if has_canonical:
        status_note += " Prefer `docs/db/` as the committed source of truth when available."
    return (
        rendered,
        render_db_readme(
            canonical_docs=canonical_db_docs,
            generated_files=DB_FILENAMES,
            status_note=status_note,
        ),
        None,
        "generated",
    )


def build_context(
    start: Path,
    *,
    dry_run: bool = False,
    skip_live_db: bool = False,
) -> ContextBuildResult:
    config = load_context_config(start)
    generated_at = _utc_timestamp()
    warnings = list(config.warnings)
    skipped: list[str] = []
    safety = [
        ".env values were not read",
        "SOPS files were not decrypted",
        "Docker was not executed",
        "Project code, tests and Make targets were not executed",
    ]
    top_files: dict[str, str] = {}

    capabilities = stabilize_capabilities_for_context_pack(
        detect_capabilities(config.project_root),
        config.project_root,
        config.output_dir,
    )
    readme_capabilities = tuple(primary_capability_results(capabilities))
    canonical_db_docs = list_canonical_db_doc_files(config.project_root)

    profile = None if dry_run else detect_active_profile()
    repo_markdown, repo_warnings = inspect_repo(config, profile)
    top_files["repo.md"] = repo_markdown
    warnings.extend(repo_warnings)

    make_markdown, make_targets = inspect_make(config.project_root)
    top_files["agent.md"] = render_agent()
    top_files["commands.md"] = render_commands(
        make_targets,
        has_makefile=(config.project_root / "Makefile").is_file(),
        declarations=config.command_declarations,
    )
    if config.include_make:
        top_files["make.md"] = make_markdown
        skipped.append("Make condition evaluation skipped: targets were parsed statically")
    else:
        skipped.append("Make summary skipped: disabled by [context].include_make")
    if config.include_structure:
        structure = inspect_structure_result(
            config.project_root,
            config.output_dir,
            max_depth=config.structure_max_depth,
            max_entries=config.structure_max_entries,
            exclude=config.structure_exclude,
            collapsed_dirs=config.structure_collapsed_dirs,
        )
        top_files["structure.md"] = structure.rendered
        if structure.truncated:
            warnings.append("Structure output truncated at configured limits")
    if config.include_python:
        top_files["python.md"] = inspect_python(config.project_root, capabilities)
    if config.include_tests:
        top_files["tests.md"] = inspect_tests(config.project_root, make_targets)
    if config.include_config:
        config_markdown, config_warnings = inspect_config(config.project_root)
        top_files["config.md"] = config_markdown
        warnings.extend(config_warnings)

    if config.include_fastapi:
        top_files["fastapi.md"] = inspect_fastapi(config.project_root, capabilities)
        skipped.append("FastAPI deep inspection skipped: static detection only")
    else:
        skipped.append("FastAPI summary skipped: disabled by [context].include_fastapi")
    if config.include_docker:
        top_files["docker.md"] = inspect_docker(config.project_root, capabilities)
        skipped.append("Docker runtime inspection skipped: static detection only")
    else:
        skipped.append("Docker summary skipped: disabled by [context].include_docker")

    db_files, db_readme, db_warning, db_status = _build_database_context(
        config,
        generated_at,
        canonical_db_docs=canonical_db_docs,
        skip_live_db=skip_live_db,
    )
    if db_warning:
        warnings.append(db_warning)

    manifest_features = pack_features(config.command_declarations)
    manifest_output_dir = relative_output_dir(config)
    manifest_files = pack_file_names(tuple(top_files.keys()), tuple(db_files.keys()))
    generated_names = manifest_files
    unique_warnings = tuple(dict.fromkeys(warnings))
    top_files["README.md"] = render_readme(
        project_name=config.project_name,
        project_root=config.project_root,
        profile=profile,
        generated_files=generated_names,
        warning_count=len(unique_warnings),
        db_status=db_status,
        capabilities=readme_capabilities,
    )
    top_files["issues.md"] = render_issues(
        unique_warnings,
        tuple(dict.fromkeys(skipped)),
        tuple(safety),
        capability_pointers=_capability_pointers(capabilities, top_files),
    )

    db_dir = config.output_dir / "db"
    db_output = {"README.md": db_readme, **db_files}
    manifest_checksums = build_pack_checksums(
        manifest_files,
        top_files=top_files,
        db_files=db_output,
    )
    top_files["context.json"] = render_context_json(
        output_dir=manifest_output_dir,
        files=manifest_files,
        features=manifest_features,
        checksums=manifest_checksums,
    )

    optional_names = {
        "structure.md",
        "python.md",
        "tests.md",
        "make.md",
        "config.md",
        "fastapi.md",
        "docker.md",
    }
    obsolete_top = tuple(sorted(optional_names - top_files.keys()))
    obsolete_db = tuple(filename for filename in DB_FILENAMES if filename not in db_files)
    planned_written = tuple(
        sorted(
            (
                *(config.output_dir / name for name in top_files),
                *(db_dir / name for name in db_output),
            )
        )
    )

    if dry_run:
        written = planned_written
    else:
        written = list(write_snapshot_files(config.output_dir, top_files, remove=obsolete_top))
        written.extend(write_snapshot_files(db_dir, db_output, remove=obsolete_db))
        written = tuple(written)

    return ContextBuildResult(
        project_root=config.project_root,
        output_dir=config.output_dir,
        written=tuple(written),
        warnings=unique_warnings,
    )
