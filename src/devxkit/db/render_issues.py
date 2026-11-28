"""Render small, deterministic quality checks from the snapshot model."""

from .models import DatabaseSnapshot, normalize_snapshot


def render_issues(snapshot: DatabaseSnapshot) -> str:
    """Render findings that need no extra catalog queries."""
    normalized = normalize_snapshot(snapshot)
    findings: list[str] = []
    table_count = sum(len(schema.tables) for schema in normalized.schemas)

    if table_count == 0:
        findings.append("No tables found in the included schemas.")

    for schema in normalized.schemas:
        if not schema.tables:
            findings.append(f"Included schema is empty: `{schema.name}`.")
        for table in schema.tables:
            if not table.primary_key:
                findings.append(f"Table without primary key: `{table.schema}.{table.name}`.")

    lines = [
        "# Database Snapshot Issues",
        "",
        f"Generated from the `{normalized.project_name}` schema snapshot.",
        "",
    ]
    if findings:
        lines.extend(f"- {finding}" for finding in findings)
    else:
        lines.append("No basic schema issues found.")
    return "\n".join(lines) + "\n"
