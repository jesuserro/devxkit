"""Deterministic standalone HTML catalog generator."""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any, TypeVar

from .discovery import Catalog, catalog_to_dict

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class HtmlCatalog:
    title: str
    body: str


def _escape(value: Any) -> str:
    return html.escape(str(value))


def _css() -> str:
    return """
:root {
  --bg: #f8f9fa;
  --fg: #212529;
  --muted: #6c757d;
  --accent: #0d6efd;
  --legacy: #fd7e14;
  --border: #dee2e6;
  --card: #ffffff;
}
* { box-sizing: border-box; }
body {
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--fg);
  line-height: 1.5;
}
header {
  position: sticky;
  top: 0;
  background: var(--card);
  border-bottom: 1px solid var(--border);
  padding: 1rem;
  z-index: 10;
}
.container { max-width: 960px; margin: 0 auto; padding: 1rem; }
h1 { font-size: 1.5rem; margin: 0 0 0.5rem; }
.search {
  width: 100%;
  padding: 0.75rem;
  font-size: 1rem;
  border: 1px solid var(--border);
  border-radius: 0.375rem;
}
.stats { color: var(--muted); font-size: 0.875rem; margin: 0.5rem 0 0; }
section { margin: 1.5rem 0; }
section h2 {
  font-size: 1.25rem;
  border-bottom: 1px solid var(--border);
  padding-bottom: 0.25rem;
}
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 0.375rem;
  padding: 0.75rem 1rem;
  margin: 0.5rem 0;
}
.card h3 {
  font-size: 1rem;
  margin: 0 0 0.25rem;
}
.card p { margin: 0.25rem 0; color: var(--muted); }
.badge {
  display: inline-block;
  font-size: 0.75rem;
  font-weight: 600;
  padding: 0.125rem 0.5rem;
  border-radius: 9999px;
  margin-right: 0.25rem;
  text-transform: uppercase;
}
.badge-status-ready, .badge-status-ok { background: #d1e7dd; color: #0f5132; }
.badge-status-missing, .badge-status-not_applicable { background: #f8d7da; color: #842029; }
.badge-status-unknown, .badge-status-warn { background: #fff3cd; color: #664d03; }
.badge-legacy { background: #ffe5d0; color: #7a2e0b; }
.badge-availability { background: #e2e3e5; color: #41464b; }
.hidden { display: none !important; }
ul.meta { margin: 0.25rem 0 0; padding-left: 1.25rem; }
ul.meta li { color: var(--muted); font-size: 0.875rem; }
""".strip()


def _js() -> str:
    return """
document.addEventListener('DOMContentLoaded', function () {
  const input = document.getElementById('search');
  const stats = document.getElementById('stats');
  const cards = Array.from(document.querySelectorAll('.card'));
  const sections = Array.from(document.querySelectorAll('section'));
  function update() {
    const q = (input.value || '').toLowerCase().trim();
    let visible = 0;
    cards.forEach(function (card) {
      const text = card.textContent.toLowerCase();
      const show = !q || text.indexOf(q) !== -1;
      card.classList.toggle('hidden', !show);
      if (show) visible++;
    });
    sections.forEach(function (section) {
      if (!section.querySelector('.card')) return;
      const hasVisible = section.querySelector('.card:not(.hidden)') !== null;
      section.classList.toggle('hidden', !hasVisible);
    });
    stats.textContent = visible + ' / ' + cards.length + ' items visible';
  }
  input.addEventListener('input', update);
  update();
});
""".strip()


def render_html(catalog: Catalog) -> str:
    """Render a single self-contained HTML file."""
    title = "DevXKit Catalog"
    body_parts: list[str] = []
    body_parts.append(f'<header><div class="container"><h1>{_escape(title)}</h1>')
    body_parts.append(
        '<input id="search" class="search" type="search" '
        'placeholder="Search commands, capabilities, skills, runbooks..." '
        'aria-label="Search catalog">'
    )
    body_parts.append('<p id="stats" class="stats"></p></div></header>')
    body_parts.append('<main class="container">')

    if catalog.notes:
        body_parts.append("<section><h2>Notes</h2>")
        for note in catalog.notes:
            body_parts.append(f"<p>{_escape(note)}</p>")
        body_parts.append("</section>")

    body_parts.append(
        _section(
            "Commands",
            catalog.commands,
            lambda entry: _command_card(entry),
        )
    )
    body_parts.append(
        _section(
            "MCP Capabilities",
            catalog.mcps,
            lambda entry: _mcp_card(entry),
        )
    )
    body_parts.append(
        _section(
            "CLI Capabilities",
            catalog.cli,
            lambda entry: _cli_card(entry),
        )
    )
    body_parts.append(
        _section(
            "Skills",
            catalog.skills,
            lambda entry: _skill_card(entry),
        )
    )
    body_parts.append(
        _section(
            "Runbooks",
            catalog.runbooks,
            lambda entry: _runbook_card(entry),
        )
    )

    body_parts.append("</main>")

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        f"<title>{_escape(title)}</title>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<style>\n{_css()}\n</style>\n"
        "</head>\n"
        "<body>\n" + "\n".join(body_parts) + "\n"
        f"<script>\n{_js()}\n</script>\n"
        "</body>\n"
        "</html>\n"
    )


def _section(name: str, items: tuple[T, ...], render_item: Any) -> str:
    lines = [f'<section data-section="{_escape(name)}"><h2>{_escape(name)} ({len(items)})</h2>']
    for item in items:
        lines.append(render_item(item))
    lines.append("</section>")
    return "\n".join(lines)


def _badges_for(entry: Any) -> str:
    parts: list[str] = []
    status = getattr(entry, "status", None)
    if status is not None:
        parts.append(
            f'<span class="badge badge-status-{_escape(status).lower()}">{_escape(status)}</span>'
        )
    availability = getattr(entry, "availability", None)
    if availability is not None:
        parts.append(f'<span class="badge badge-availability">{_escape(availability)}</span>')
    if getattr(entry, "legacy", False):
        parts.append('<span class="badge badge-legacy">legacy</span>')
    if getattr(entry, "effective", True) is False:
        parts.append('<span class="badge">overridden</span>')
    return " ".join(parts)


def _command_card(entry) -> str:
    effects = ", ".join(entry.effects) if entry.effects else "UNCLASSIFIED"
    return (
        f'<div class="card" data-kind="command" data-path="{_escape(entry.path)}">\n'
        f"  <h3><code>{_escape(entry.path)}</code></h3>\n"
        f"  <p>{_escape(entry.help)}</p>\n"
        f"  <div>{_badges_for(entry)}</div>\n"
        f"  <p><small>effects: {_escape(effects)}</small></p>\n"
        "</div>"
    )


def _mcp_card(entry) -> str:
    return (
        f'<div class="card" data-kind="mcp" data-id="{_escape(entry.id)}">\n'
        f"  <h3>{_escape(entry.id)}</h3>\n"
        f"  <p>{_escape(entry.description)}</p>\n"
        f"  <div>{_badges_for(entry)}</div>\n"
        f'  <ul class="meta"><li>use when: {_escape("; ".join(entry.use_when))}</li>'
        f"<li>not for: {_escape('; '.join(entry.not_for))}</li></ul>\n"
        "</div>"
    )


def _cli_card(entry) -> str:
    return (
        f'<div class="card" data-kind="cli" data-id="{_escape(entry.id)}">\n'
        f"  <h3><code>{_escape(entry.command)}</code></h3>\n"
        f"  <div>{_badges_for(entry)}</div>\n"
        f'  <ul class="meta"><li>use when: {_escape("; ".join(entry.use_when))}</li>'
        f"<li>not for: {_escape('; '.join(entry.not_for))}</li></ul>\n"
        "</div>"
    )


def _skill_card(entry) -> str:
    return (
        f'<div class="card" data-kind="skill" data-id="{_escape(entry.id)}">\n'
        f"  <h3>{_escape(entry.title)}</h3>\n"
        f"  <p>{_escape(entry.description or '')}</p>\n"
        f"  <div>{_badges_for(entry)}</div>\n"
        f"  <p><small>source: {_escape(entry.source)}</small></p>\n"
        "</div>"
    )


def _runbook_card(entry) -> str:
    return (
        f'<div class="card" data-kind="runbook" data-id="{_escape(entry.id)}">\n'
        f"  <h3>{_escape(entry.title)}</h3>\n"
        f"  <p>{_escape(entry.description or '')}</p>\n"
        f"  <p><small>source: {_escape(entry.source)} · kind: {_escape(entry.kind)}</small></p>\n"
        "</div>"
    )


def _render_text(catalog: Catalog) -> str:
    lines = ["devxkit catalog", ""]
    lines.extend(f"- {note}" for note in catalog.notes)
    lines.append("")
    lines.append(f"Commands ({len(catalog.commands)}):")
    for entry in catalog.commands:
        legacy = " (legacy)" if entry.legacy else ""
        effects = f" [{', '.join(entry.effects)}]" if entry.effects else ""
        lines.append(f"  {entry.path}{legacy}{effects} — {entry.help}")
    lines.append("")
    lines.append(f"MCPs ({len(catalog.mcps)}):")
    for entry in catalog.mcps:
        lines.append(f"  {entry.id}: {entry.status} ({entry.availability})")
    lines.append("")
    lines.append(f"CLI ({len(catalog.cli)}):")
    for entry in catalog.cli:
        legacy = " (legacy)" if entry.legacy else ""
        lines.append(f"  {entry.command}{legacy}: {entry.status} ({entry.availability})")
    lines.append("")
    lines.append(f"Skills ({len(catalog.skills)}):")
    for entry in catalog.skills:
        lines.append(f"  {entry.id}: {entry.status} ({entry.source})")
    lines.append("")
    lines.append(f"Runbooks ({len(catalog.runbooks)}):")
    for entry in catalog.runbooks:
        lines.append(f"  {entry.id}: {entry.title}")
    lines.append("")
    return "\n".join(lines)


__all__ = ["HtmlCatalog", "_render_text", "catalog_to_dict", "render_html"]
