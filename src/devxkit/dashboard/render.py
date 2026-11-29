"""Deterministic standalone HTML dashboard over the typed ecosystem snapshot.

The only data source is the #23 snapshot payload (``ecosystem.snapshot``): no
second collector lives here. The page embeds inline CSS/JS only — no external
font, CDN, image, link or any network reference — and is a static
point-in-time observation, never live monitoring. Every untrusted field is
HTML-escaped; the snapshot already scrubbed those fields, and the renderer
escapes again instead of trusting the caller.
"""

from __future__ import annotations

import html
from typing import Any

DASHBOARD_GENERATOR = "devxkit dashboard build"
REFRESH_COMMAND = "devxkit dashboard build"
TITLE = "DevXKit Control Center"

REPO_SOURCE_ORDER = (
    "identity",
    "git",
    "version",
    "project",
    "delivery",
    "local_ci",
    "hosted_checks",
    "tasks",
    "ownership",
    "events",
    "toolchain",
    "knowledge",
)
_KNOWN_STATUSES = ("ok", "unknown", "stale", "error", "skipped")


# --------------------------------------------------------------------- helpers


def _esc(value: Any) -> str:
    """Escape one untrusted value for text or attribute context."""
    return html.escape(str(value), quote=True)


def _mapping(value: Any) -> dict[str, Any]:
    """A dict from an untrusted payload, or an empty one; never ``None``."""
    return value if isinstance(value, dict) else {}


def _env(sources: dict[str, Any], name: str) -> dict[str, Any]:
    env = sources.get(name)
    return env if isinstance(env, dict) else {}


def _data(env: dict[str, Any]) -> dict[str, Any]:
    data = env.get("data")
    return data if isinstance(data, dict) else {}


def _opt(value: Any, placeholder: str = "-") -> str:
    text = "" if value is None else str(value)
    return text if text else placeholder


def _badge(status: Any, label: str | None = None) -> str:
    word = str(status or "unknown").lower()
    cls = word if word in _KNOWN_STATUSES else "unknown"
    return f'<span class="badge badge-status-{cls}">{_esc(label or word)}</span>'


def _source_badges(sources: dict[str, Any]) -> str:
    """Chips for every non-healthy source; skipped offline sources stay quiet."""
    chips: list[str] = []
    for name in REPO_SOURCE_ORDER:
        env = _env(sources, name)
        status = str(env.get("status") or "unknown").lower()
        if status in ("error", "stale", "unknown"):
            chips.append(_badge(status, f"{name} {status}"))
    if not chips:
        if any(_env(sources, name).get("status") == "skipped" for name in REPO_SOURCE_ORDER):
            chips.append(_badge("skipped", "observed sources ok; some skipped"))
        else:
            chips.append(_badge("ok", "all sources ok"))
    return " ".join(chips)


def _dl(rows: list[tuple[str, str]]) -> str:
    if not rows:
        return ""
    items = "".join(
        f"\n  <dt>{_esc(term)}</dt>\n  <dd>{definition}</dd>" for term, definition in rows
    )
    return f'<dl class="facts">{items}\n</dl>'


def _refresh_command(payload: dict[str, Any]) -> str:
    options = _mapping(payload.get("options"))
    flags = []
    if options.get("network"):
        flags.append("--network")
    if options.get("quota"):
        flags.append("--quota")
    return " ".join([REFRESH_COMMAND, *flags])


# ----------------------------------------------------------------- repo facts


def _version_facts(version: dict[str, Any]) -> list[tuple[str, str]]:
    """Declared manifest vs observed local tags vs installed, kept distinct."""
    declared = version.get("declared") or {}
    tag = version.get("tag") or {}
    installed = version.get("installed") or {}
    head_tags = [str(name) for name in (version.get("head_tags") or [])]
    nearest = version.get("nearest_reachable") or {}
    parts: list[str] = []

    declared_line = "no declared version (manifest)"
    if declared.get("version"):
        declared_line = (
            f"declared <code>{_esc(declared['version'])}</code>"
            f" ({_esc(declared.get('file') or 'manifest')})"
        )
    parts.append(declared_line)

    if version.get("declared_matches_head_tag") is False:
        parts.append(
            '<span class="badge badge-status-stale">declared != head tag</span>'
            " manifest version and observed HEAD tag disagree; both are shown"
        )
    elif version.get("declared_matches_head_tag") is True:
        parts.append("manifest version matches an observed HEAD tag")

    if head_tags:
        parts.append(
            "observed at HEAD: " + ", ".join(f"<code>{_esc(name)}</code>" for name in head_tags)
        )
    else:
        parts.append("no version-shaped tag at HEAD")

    if nearest.get("name"):
        behind = nearest.get("commits_behind_head")
        if behind:
            parts.append(
                f"last release point: <code>{_esc(nearest['name'])}</code> "
                f"({_esc(behind)} commits behind HEAD) - historical, not current"
            )
        else:
            parts.append(f"nearest reachable tag <code>{_esc(nearest['name'])}</code> is at HEAD")

    if tag.get("state") in ("at_head", "elsewhere"):
        parts.append(f"tag for declared version: {_esc(tag['state'])} ({_esc(tag.get('name'))})")

    installed_line = f"installed: {_esc(_opt(installed.get('version')))}"
    if installed.get("state"):
        installed_line += f" ({_esc(installed['state'])})"
    if installed.get("matches_declared") is False:
        installed_line += " - differs from declared"
    parts.append(installed_line + "; scope: the devxkit environment only")

    return [("Version", " · ".join(f"<span>{part}</span>" for part in parts))]


def _git_facts(git: dict[str, Any]) -> list[tuple[str, str]]:
    if not git:
        return []
    head = str(git.get("head") or "?")
    branch = "detached HEAD" if git.get("detached") else _opt(git.get("branch"), "unknown branch")
    dirty = "dirty" if git.get("dirty") else "clean"
    changed = git.get("changed_entries")
    dirty_line = (
        f"{dirty} ({changed} changed)" if git.get("dirty") and changed is not None else dirty
    )
    sync = git.get("sync") or {}
    sync_line = f"sync: {_esc(_opt(sync.get('state')))}"
    if sync.get("ahead") is not None:
        sync_line += f" (ahead {_esc(sync['ahead'])}, behind {_esc(sync['behind'])})"
    if sync.get("reason"):
        sync_line += f" - {_esc(sync['reason'])}"
    sync_line += "; local tracking ref, no fetch"
    spans = [
        f"branch <code>{_esc(branch)}</code>",
        f"HEAD <code>{_esc(head[:10])}</code>",
        _esc(dirty_line),
        sync_line,
    ]
    return [("Git", " · ".join(f"<span>{span}</span>" for span in spans))]


def _project_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    identity = _data(_env(sources, "identity"))
    project = _data(_env(sources, "project"))
    parts: list[str] = []
    if identity.get("project"):
        parts.append(f"project <code>{_esc(identity['project'])}</code> (from .project.toml)")
    else:
        parts.append("no .project.toml project name")
    if project:
        counts = project.get("counts") or {}
        parts.append(
            f"adoption doctor: {_esc(_opt(project.get('result')))} "
            f"(ok {_esc(counts.get('ok'))}, warnings {_esc(counts.get('warnings'))}, "
            f"errors {_esc(counts.get('errors'))})"
        )
    return [("Project", " · ".join(f"<span>{part}</span>" for part in parts))] if parts else []


def _local_ci_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "local_ci")
    data = _data(env)
    status = str(env.get("status") or "unknown")
    parts: list[str] = [_badge(status)]
    if data.get("current") is True:
        steps = data.get("steps") or []
        passed = sum(1 for step in steps if step.get("status") == "pass")
        parts.append(
            f"<code>{_esc(_opt(data.get('result')))}</code> for current HEAD "
            f"- verified local evidence ({passed}/{len(steps)} steps pass)"
        )
        if data.get("finished_at"):
            parts.append(f"finished {_esc(data['finished_at'])}")
    else:
        historical = data.get("historical") or {}
        if historical:
            parts.append(
                f"historical run <code>{_esc(_opt(historical.get('result')))}</code> "
                f"at {_esc(_opt(historical.get('head'), '?')[:10])} - does not describe the "
                "current worktree; never read as a current pass"
            )
        elif env.get("detail"):
            parts.append(f"no verified current evidence - {_esc(env['detail'])}")
        else:
            parts.append("no verified current local evidence")
    parts.append("hosted checks are a separate fact, never substituted here")
    return [("Local CI (exact local evidence)", " · ".join(parts))]


def _hosted_ci_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "hosted_checks")
    status = str(env.get("status") or "unknown")
    data = _data(env)
    parts: list[str] = [_badge(status)]
    if status == "skipped":
        parts.append("not evaluated offline - pass --network to check the exact HEAD on GitHub")
    elif status == "ok":
        counts = data.get("counts") or {}
        summary = ", ".join(f"{_esc(k)} {_esc(v)}" for k, v in counts.items())
        parts.append(
            f"GitHub check-runs for this HEAD: {_esc(_opt(data.get('status')))}"
            + (f" ({summary})" if summary else "")
        )
    elif env.get("detail"):
        parts.append(f"remote check state could not be established - {_esc(env['detail'])}")
    else:
        parts.append("remote check state unknown; not a local pass")
    return [("Hosted CI (GitHub, exact HEAD)", " · ".join(parts))]


def _tasks_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "tasks")
    status = str(env.get("status") or "unknown")
    data = _data(env)
    parts: list[str] = [_badge(status)]
    if status == "skipped":
        parts.append(
            "open-issue waves not evaluated offline - pass --network (GitHub stays the authority)"
        )
        return [("Task waves", " · ".join(parts))]
    counts = data.get("counts") or {}
    ready = counts.get("ready")
    parts.append(
        f"readiness: ready {_esc(ready)} · blocked {_esc(counts.get('blocked'))} · "
        f"unknown {_esc(counts.get('unknown'))} · closed {_esc(counts.get('closed'))}"
    )
    if data.get("graph_complete") is False:
        parts.append(
            f"graph incomplete - no task is reported ready; "
            f"unverified ready: {_esc(data.get('unverified_ready'))}"
        )
        problems = data.get("problems") or {}
        if problems:
            parts.append(
                "problems: " + ", ".join(f"{_esc(k)} x{_esc(v)}" for k, v in problems.items())
            )
        return [("Task waves", " · ".join(parts))]
    waves = data.get("waves") or []
    if not waves:
        parts.append("no waves planned from the current open issues")
    for wave in waves:
        refs = ", ".join(
            f"{_esc(task.get('ref'))} {_esc(task.get('title'))}"
            + (" (+more)" if wave.get("truncated") else "")
            for task in (wave.get("tasks") or [])[:3]
        )
        more = " (+more)" if wave.get("truncated") else ""
        parts.append(f"wave {_esc(wave.get('wave'))}: {refs}{more}")
    if data.get("unschedulable"):
        parts.append(
            f"unschedulable: {_esc(data.get('unschedulable_total'))} "
            f"(cycles: {_esc(data.get('cycles'))})"
        )
    return [("Task waves", " · ".join(f"<span>{part}</span>" for part in parts))]


def _ownership_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "ownership")
    data = _data(env)
    reservation = data.get("reservation")
    parts: list[str] = []
    if isinstance(reservation, dict):
        owner = data.get("owner_process") or {}
        parts.append(
            f"reserved by <code>{_esc(_opt(reservation.get('worker')))}</code> "
            f"({_esc(_opt(reservation.get('provider')))}/{_esc(_opt(reservation.get('model')))})"
            f" for task <code>{_esc(_opt(reservation.get('task')))}</code>"
        )
        if owner.get("verdict"):
            parts.append(f"owner process verdict: {_esc(owner['verdict'])}")
        if data.get("head_drift") is True:
            parts.append('<span class="badge badge-status-stale">HEAD drifted since claim</span>')
    else:
        parts.append(
            "no reservation recorded - absence of a record does not prove no writer exists"
        )
    return [("Ownership (explicit reservation)", " · ".join(parts))]


def _presence_facts(name: str, processes: list[dict[str, Any]]) -> list[tuple[str, str]]:
    mine = [agent for agent in processes if agent.get("inventory_repo") == name]
    parts: list[str] = []
    if mine:
        named = " · ".join(
            f"{_esc(agent.get('agent'))} {_esc(_opt(agent.get('state')))}" for agent in mine[:4]
        )
        parts.append(named + " - process presence only; not busy/idle, not quota, not ownership")
    else:
        parts.append("no agent process observed for this repository (presence only)")
    return [("Agent presence", " ".join(parts))]


def _toolchain_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    data = _data(_env(sources, "toolchain"))
    if not data:
        return []
    attention = data.get("attention") or []
    parts: list[str] = [f"{_esc(_opt(data.get('tools')))} tools observed (no tool was invoked)"]
    if attention:
        names = ", ".join(
            f"{_esc(item.get('name'))} "
            f'<span class="badge badge-status-error">{_esc(item.get("status"))}</span>'
            for item in attention[:6]
        )
        parts.append(f"attention: {names}")
    else:
        parts.append("no missing/mismatched/unverifiable tool reported")
    return [("Toolchain", " · ".join(f"<span>{part}</span>" for part in parts))]


def _events_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "events")
    data = _data(env)
    status = str(env.get("status") or "unknown")
    parts: list[str] = [_badge(status)]
    if data:
        counts = data.get("counts") or {}
        parts.append(
            f"ledger: {_esc(_opt(counts.get('total')))} events "
            f"({_esc(data.get('error_events'))} error) "
            "- historical observations, not live readiness"
        )
    elif env.get("detail"):
        parts.append(f"no event ledger - {_esc(env['detail'])}")
    else:
        parts.append("no event ledger observed")
    return [("Event status", " · ".join(parts))]


def _knowledge_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    data = _data(_env(sources, "knowledge"))
    if not data:
        return []
    by_kind = data.get("by_kind") or {}
    kinds = ", ".join(f"{_esc(k)} {_esc(v)}" for k, v in by_kind.items())
    parts = [
        f"{_esc(_opt(data.get('total')))} knowledge sources" + (f" ({kinds})" if kinds else "")
    ]
    if data.get("missing"):
        parts.append(f"missing: {_esc(data['missing'])}")
    return [("Knowledge", " · ".join(f"<span>{part}</span>" for part in parts))]


def _delivery_facts(sources: dict[str, Any]) -> list[tuple[str, str]]:
    env = _env(sources, "delivery")
    data = _data(env)
    if not data:
        return []
    parts: list[str] = [f"readiness: {_esc(_opt(data.get('readiness')))}"]
    if data.get("blockers"):
        parts.append(f"blockers: {_esc(', '.join(str(b) for b in data['blockers'][:3]))}")
    plan = data.get("release_plan")
    if isinstance(plan, dict) and plan.get("queried"):
        status = _opt(plan.get("status"))
        parts.append(
            f"remote release state: {_esc(status)}; "
            f"tag {_esc(_opt(plan.get('tag')))} "
            "- remote verification, distinct from local tag observation"
        )
        if plan.get("error"):
            parts.append(f"remote release error: {_esc(plan['error'])}")
        elif status == "published":
            parts.append("release already published; creating another is not applicable")
        elif status == "not_applicable":
            parts.append("release creation: not applicable (no declared version)")
        else:
            readiness = "ready" if plan.get("can_create") else "blocked"
            parts.append(f"release creation readiness: {readiness}")
    return [("Delivery", " · ".join(f"<span>{part}</span>" for part in parts))]


def _repo_card(item: dict[str, Any], processes: list[dict[str, Any]]) -> str:
    name = str(item.get("name") or "?")
    sources = _mapping(item.get("sources"))
    rows: list[tuple[str, str]] = []
    rows += _project_facts(sources)
    rows += _version_facts(_data(_env(sources, "version")))
    rows += _git_facts(_data(_env(sources, "git")))
    rows += _local_ci_facts(sources)
    rows += _hosted_ci_facts(sources)
    rows += _tasks_facts(sources)
    rows += _ownership_facts(sources)
    rows += _presence_facts(name, processes)
    rows += _delivery_facts(sources)
    rows += _toolchain_facts(sources)
    rows += _events_facts(sources)
    rows += _knowledge_facts(sources)
    return (
        f'<div class="card" data-kind="repo" data-name="{_esc(name)}">\n'
        f"  <h3>{_esc(name)}</h3>\n"
        f'  <p class="sources">{_source_badges(sources)}</p>\n'
        f"  {_dl(rows)}\n"
        "</div>"
    )


# ------------------------------------------------------------------ host cards


def _processes_card(processes_env: dict[str, Any]) -> str:
    status = str(processes_env.get("status") or "unknown")
    data = _data(processes_env)
    rows: list[tuple[str, str]] = []
    agents = data.get("agents") or []
    if agents:
        lines = [
            f"{_esc(agent.get('agent'))} - state {_esc(_opt(agent.get('state')))}"
            + (
                f" - repo <code>{_esc(agent['inventory_repo'])}</code>"
                if agent.get("inventory_repo")
                else ""
            )
            for agent in agents[:12]
        ]
        rows.append(("Agent processes", "<br>".join(lines)))
        if data.get("truncated"):
            rows.append(("Truncated", "yes - more processes exist than are shown"))
    elif processes_env.get("detail"):
        rows.append(("Agent processes", _esc(processes_env["detail"])))
    else:
        rows.append(("Agent processes", "none observed"))
    rows.append(
        (
            "Claim",
            _esc(
                data.get("claim")
                or "process presence only; not busy/idle, not quota, not task ownership"
            ),
        )
    )
    return (
        f'<div class="card" data-kind="host-processes">\n'
        f"  <h3>Host agent processes</h3>\n"
        f'  <p class="sources">{_badge(status, f"processes {status}")}</p>\n'
        f"  {_dl(rows)}\n"
        "</div>"
    )


def _quota_card(quota_env: dict[str, Any]) -> str:
    status = str(quota_env.get("status") or "unknown")
    data = _data(quota_env)
    rows: list[tuple[str, str]] = []
    if status == "skipped":
        rows.append(
            (
                "Quota",
                "not probed - pass --quota to observe provider windows "
                "(no model turn, no credential read)",
            )
        )
    else:
        for provider in data.get("providers") or []:
            provider_status = str(provider.get("status") or "unknown")
            line = [_badge(provider_status, f"{provider.get('provider')} {provider_status}")]
            if provider.get("reason"):
                line.append(_esc(provider["reason"]))
            windows = provider.get("windows") or []
            for window in windows:
                remaining = f"{_esc(_opt(window.get('percent_remaining')))}% remaining"
                if window.get("resets_at"):
                    remaining += f", resets {_esc(window['resets_at'])}"
                if window.get("freshness"):
                    remaining += f", {_esc(window['freshness'])}"
                line.append(f"{_esc(_opt(window.get('name')))}: {remaining}")
            rows.append((_opt(provider.get("provider"), "provider"), "<br>".join(line)))
        rows.append(
            ("Claim", "per-provider native evidence; unknown/stale/error is never availability")
        )
    return (
        f'<div class="card" data-kind="host-quota">\n'
        f"  <h3>Host quota windows</h3>\n"
        f'  <p class="sources">{_badge(status, f"quota {status}")}</p>\n'
        f"  {_dl(rows)}\n"
        "</div>"
    )


def _capabilities_card(capabilities_env: dict[str, Any]) -> str:
    status = str(capabilities_env.get("status") or "unknown")
    data = _data(capabilities_env)
    rows: list[tuple[str, str]] = []
    if data:
        ready = ", ".join(data.get("cli_ready") or []) or "none"
        missing = ", ".join(data.get("cli_missing") or []) or "none"
        mcps = ", ".join(data.get("mcps_declared") or []) or "none"
        rows.append(("CLI ready (PATH presence only)", _esc(ready)))
        rows.append(("CLI missing", _esc(missing)))
        rows.append(("MCPs declared", f"{_esc(mcps)} - declared intent, not connected"))
        rows.append(
            (
                "Skills",
                f"{_esc(_opt(data.get('skills')))} effective "
                f"({_esc(data.get('skills_scope') or '')})",
            )
        )
    elif capabilities_env.get("detail"):
        rows.append(("Capabilities", _esc(capabilities_env["detail"])))
    return (
        f'<div class="card" data-kind="host-capabilities">\n'
        f"  <h3>Host tooling and MCP</h3>\n"
        f'  <p class="sources">{_badge(status, f"capabilities {status}")}</p>\n'
        f"  {_dl(rows)}\n"
        "</div>"
    )


# -------------------------------------------------------------------- summary


def _coverage_rows(coverage: dict[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    names = list(REPO_SOURCE_ORDER) + sorted(
        name for name in coverage if name not in REPO_SOURCE_ORDER
    )
    for name in names:
        bucket = coverage.get(name)
        if not isinstance(bucket, dict):
            continue
        chips = []
        for status in ("ok", "unknown", "stale", "error", "skipped"):
            count = bucket.get(status)
            if count:
                chips.append(_badge(status, f"{status} {count}"))
        if not chips:
            chips = [_badge("unknown", "unknown 0")]
        rows.append((name, " ".join(chips)))
    return rows


def _snapshot_section(payload: dict[str, Any]) -> str:
    inventory = _mapping(payload.get("inventory"))
    options = _mapping(payload.get("options"))
    rows: list[tuple[str, str]] = []
    rows.append(("Generated at", _esc(_opt(payload.get("generated_at")))))
    rows.append(("Repositories", _esc(_opt(inventory.get("repos")))))
    option_line = []
    for key in ("network", "quota"):
        option_line.append(f"{key} {'on' if options.get(key) else 'off'}")
    rows.append(
        (
            "Collection options",
            _esc(" · ".join(option_line)) + " (local paths are never collected for the page)",
        )
    )
    complete = payload.get("complete")
    if complete is True:
        rows.append(("Completeness", _badge("ok", "all sources collected")))
    else:
        rows.append(
            (
                "Completeness",
                _badge("error", f"source errors: {_esc(_opt(payload.get('error_sources')))}"),
            )
        )
    if inventory.get("error"):
        rows.append(
            (
                "Inventory problem",
                _badge("error", "inventory error") + f" {_esc(inventory['error'])}",
            )
        )
    rows += _coverage_rows(payload.get("coverage") or {})
    rows.append(
        (
            "Refresh",
            "static snapshot - re-run "
            f"<code>{_esc(_refresh_command(payload))}</code> to refresh; "
            "use the same inventory, repository scope and output as the original invocation; "
            "this page never refreshes itself",
        )
    )
    heading = f"Snapshot ({_esc(_opt(inventory.get('repos')))} repositories)"
    return f'<section data-section="snapshot"><h2>{heading}</h2>{_dl(rows)}</section>'


# ---------------------------------------------------------------------- render


def _css() -> str:
    return """
:root {
  --bg: #f8f9fa;
  --fg: #212529;
  --muted: #6c757d;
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
.container { max-width: 1100px; margin: 0 auto; padding: 1rem; }
h1 { font-size: 1.5rem; margin: 0 0 0.5rem; }
h2 { font-size: 1.25rem; border-bottom: 1px solid var(--border); padding-bottom: 0.25rem; }
h3 { font-size: 1rem; margin: 0 0 0.25rem; }
.claim { color: var(--muted); font-size: 0.875rem; margin: 0.25rem 0; }
.search {
  width: 100%;
  padding: 0.75rem;
  font-size: 1rem;
  border: 1px solid var(--border);
  border-radius: 0.375rem;
}
.stats { color: var(--muted); font-size: 0.875rem; margin: 0.5rem 0 0; }
section { margin: 1.5rem 0; }
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 0.375rem;
  padding: 0.75rem 1rem;
  margin: 0.5rem 0;
}
.card p.sources { color: var(--muted); font-size: 0.875rem; margin: 0.25rem 0; }
.badge {
  display: inline-block;
  font-size: 0.75rem;
  font-weight: 600;
  padding: 0.125rem 0.5rem;
  border-radius: 9999px;
  margin-right: 0.25rem;
  text-transform: uppercase;
  white-space: nowrap;
}
.badge-status-ok { background: #d1e7dd; color: #0f5132; }
.badge-status-error { background: #f8d7da; color: #842029; }
.badge-status-unknown { background: #fff3cd; color: #664d03; }
.badge-status-stale { background: #ffe5d0; color: #7a2e0b; }
.badge-status-skipped { background: #e2e3e5; color: #41464b; }
.hidden { display: none !important; }
dl.facts {
  display: grid;
  grid-template-columns: minmax(10rem, max-content) 1fr;
  gap: 0.25rem 1rem;
  margin: 0.5rem 0 0;
}
dl.facts dt {
  color: var(--muted);
  font-size: 0.875rem;
  font-weight: 600;
}
dl.facts dd { margin: 0; font-size: 0.875rem; }
code { background: #e9ecef; border-radius: 0.25rem; padding: 0 0.25rem; }
footer { border-top: 1px solid var(--border); margin-top: 2rem; padding: 1rem; }
footer p { color: var(--muted); font-size: 0.875rem; margin: 0.25rem 0; }
@media (max-width: 640px) {
  .container { padding: 0.5rem; }
  dl.facts { grid-template-columns: 1fr; gap: 0; }
  dl.facts dt { margin-top: 0.5rem; }
}
""".strip()


def _js() -> str:
    return """
document.addEventListener('DOMContentLoaded', function () {
  var input = document.getElementById('search');
  var stats = document.getElementById('stats');
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card'));
  var sections = Array.prototype.slice.call(document.querySelectorAll('section'));
  function update() {
    var q = (input.value || '').toLowerCase().trim();
    var visible = 0;
    cards.forEach(function (card) {
      var text = card.textContent.toLowerCase();
      var show = !q || text.indexOf(q) !== -1;
      card.classList.toggle('hidden', !show);
      if (show) visible++;
    });
    sections.forEach(function (section) {
      if (!section.querySelector('.card')) return;
      var hasVisible = section.querySelector('.card:not(.hidden)') !== null;
      section.classList.toggle('hidden', !hasVisible);
    });
    stats.textContent = visible + ' / ' + cards.length + ' cards visible';
  }
  input.addEventListener('input', update);
  update();
});
""".strip()


def render_dashboard(payload: dict[str, Any]) -> str:
    """Render the snapshot payload as one self-contained deterministic HTML file."""
    host = _mapping(payload.get("host"))
    processes_env = _mapping(host.get("processes"))
    processes_data = _data(processes_env)
    processes = [a for a in (processes_data.get("agents") or []) if isinstance(a, dict)]
    repos = [r for r in (payload.get("repos") or []) if isinstance(r, dict)]

    body: list[str] = []
    body.append('<header><div class="container">')
    body.append(f"<h1>{_esc(TITLE)}</h1>")
    body.append(
        '<p class="claim">Static point-in-time snapshot - not live monitoring. '
        "This page embeds everything and contacts nothing.</p>"
    )
    body.append(
        f'<p class="claim">Generated {_esc(_opt(payload.get("generated_at")))} by '
        f"<code>{_esc(payload.get('generator') or DASHBOARD_GENERATOR)}</code> - "
        f"refresh: <code>{_esc(_refresh_command(payload))}</code> "
        "with the original inventory, scope and output.</p>"
    )
    body.append(
        '<input id="search" class="search" type="search" '
        'placeholder="Filter repositories, agents, quota providers..." '
        'aria-label="Filter dashboard cards">'
    )
    body.append('<p id="stats" class="stats" aria-live="polite"></p>')
    body.append("</div></header>")
    body.append('<main class="container">')

    body.append(_snapshot_section(payload))

    body.append(f'<section data-section="repos"><h2>Repositories ({len(repos)})</h2>')
    for item in repos:
        body.append(_repo_card(item, processes))
    if not repos:
        body.append('<p class="claim">No repository was collected.</p>')
    body.append("</section>")

    body.append('<section data-section="host"><h2>Host</h2>')
    quota_env = _mapping(host.get("quota"))
    capabilities_env = _mapping(host.get("capabilities"))
    body.append(_processes_card(processes_env))
    body.append(_quota_card(quota_env))
    body.append(_capabilities_card(capabilities_env))
    body.append("</section>")

    body.append("</main>")
    body.append(
        '<footer><div class="container">\n'
        f"<p>{_esc(payload.get('claim') or '')}</p>\n"
        "<p>Read-only collection; the page shows presence, evidence and unknowns - "
        "never availability. Owner-only output; treat it as private.</p>\n"
        "</div></footer>"
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        f"<title>{_esc(TITLE)}</title>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<style>\n{_css()}\n</style>\n"
        "</head>\n"
        "<body>\n" + "\n".join(body) + "\n"
        f"<script>\n{_js()}\n</script>\n"
        "</body>\n"
        "</html>\n"
    )


__all__ = [
    "DASHBOARD_GENERATOR",
    "REPO_SOURCE_ORDER",
    "TITLE",
    "render_dashboard",
]
