"""Human-readable Markdown rendering for database snapshots."""

from .models import DatabaseSnapshot, ForeignKeySnapshot, normalize_snapshot


def _cell(value: object) -> str:
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _foreign_key_target(foreign_key: ForeignKeySnapshot) -> str:
    columns = ", ".join(foreign_key.target_columns)
    return f"{foreign_key.target_schema}.{foreign_key.target_table}({columns})"


def render_markdown(snapshot: DatabaseSnapshot) -> str:
    normalized = normalize_snapshot(snapshot)
    lines = [
        "# Database Snapshot",
        "",
        "## Metadata",
        "",
        f"- Project: `{normalized.project_name}`",
        f"- Engine: `{normalized.engine}`",
        f"- Generated at: `{normalized.generated_at}`",
        "",
        "## Schemas",
        "",
    ]
    if normalized.schemas:
        lines.extend(f"- `{schema.name}`" for schema in normalized.schemas)
    else:
        lines.append("No schemas found.")

    lines.extend(["", "## Tables", ""])
    table_count = 0
    all_foreign_keys: list[ForeignKeySnapshot] = []
    for schema in normalized.schemas:
        for table in schema.tables:
            table_count += 1
            all_foreign_keys.extend(table.foreign_keys)
            lines.extend(
                [
                    f"### {schema.name}.{table.name}",
                    "",
                    f"Kind: `{table.kind}`",
                    "",
                    "| Column | Type | Nullable | Default | PK | FK |",
                    "|---|---|---:|---|---:|---:|",
                ]
            )
            for column in table.columns:
                lines.append(
                    "| "
                    + " | ".join(
                        (
                            _cell(column.name),
                            _cell(column.data_type),
                            "Yes" if column.nullable else "No",
                            _cell(column.default),
                            "Yes" if column.is_primary_key else "",
                            _cell(column.foreign_key) if column.foreign_key else "",
                        )
                    )
                    + " |"
                )
            lines.append("")
    if table_count == 0:
        lines.append("No tables found.\n")

    lines.extend(["## Foreign Keys", ""])
    if all_foreign_keys:
        lines.extend(
            [
                "| Constraint | Source | Target |",
                "|---|---|---|",
            ]
        )
        for foreign_key in sorted(all_foreign_keys, key=lambda item: item.constraint_name):
            source_columns = ", ".join(foreign_key.source_columns)
            source = f"{foreign_key.source_schema}.{foreign_key.source_table}({source_columns})"
            lines.append(
                f"| {_cell(foreign_key.constraint_name)} | {_cell(source)} | "
                f"{_cell(_foreign_key_target(foreign_key))} |"
            )
    else:
        lines.append("No foreign keys found.")
    return "\n".join(lines).rstrip() + "\n"
