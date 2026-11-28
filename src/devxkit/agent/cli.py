"""Typer commands for lightweight agent slice orchestration."""

import sys
from pathlib import Path
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION
from ..paths import DotfilesRootError
from ..skills.config import SkillsConfigError
from .backend_contract import BackendRole
from .callback_cli import app as callback_app
from .capabilities import (
    CapabilitiesError,
    build_capabilities,
    render_capabilities,
    render_capabilities_json,
)
from .clipboard import ClipboardError, read_clipboard
from .closure import (
    ClosureError,
    create_closure_request,
    read_closure_request,
    render_closure_result,
    write_validation_evidence,
)
from .config import AgentConfigError, load_agent_config
from .dispatch_cli import app as dispatch_app
from .doctor import build_doctor_report, render_doctor_report
from .github import GitHubCliError, create_issue, git_root, view_issue
from .handoff import HandoffError, ParsedHandoff, parse_handoff
from .inventory import build_inventory, render_inventory, render_inventory_json
from .metadata import MetadataError
from .observability import main as observability_main
from .ops import PrCreateError, build_pr_create_plan, create_pr_for_issue
from .preflight import (
    PreflightError,
    build_postflight_report,
    build_preflight_report,
    render_postflight,
    render_postflight_json,
    render_preflight,
    render_preflight_json,
)
from .prepare import prepare_slice
from .publication import PublicationError, publish_delivery_pack
from .report import (
    PrReport,
    build_pr_report,
    build_scorecard,
    format_merge_ready_verdict,
    format_missing_pr_reason,
    format_scorecard_section,
    render_pr_report_json,
)
from .run import (
    RunError,
    _costly_backend_block_message,
    _write_blocked_costly_backend_run,
    build_run_plan,
    execute_run,
    render_run_plan,
    render_run_result,
    working_tree_dirty,
)
from .slice_skills import (
    SkillsError,
    append_required_skills_section,
    load_project_enabled_skills,
    merge_required_skills,
    parse_skills_csv,
    resolve_required_skills,
)
from .start import SliceStartError, start_slice
from .usage import format_duration_seconds, format_token_count
from .usage_cli import usage_app
from .validate import (
    ValidationError,
    probe_git_metadata_writability,
    render_validation_report,
    validate_slice,
    validation_exit_code,
)
from .workspace_devxkit import detect_workspace_devxkit_state, format_workspace_devxkit_notice

app = typer.Typer(help="Lightweight GitHub issue driven agent workflows.", no_args_is_help=True)
slice_app = typer.Typer(help="Prepare issue-backed implementation slices.", no_args_is_help=True)
ops_app = typer.Typer(help="Run mechanical post-implementation operations.", no_args_is_help=True)
app.add_typer(slice_app, name="slice")
app.add_typer(ops_app, name="ops")
app.add_typer(usage_app, name="usage")
app.add_typer(dispatch_app, name="dispatch")
app.add_typer(callback_app, name="callback")


_PASSTHROUGH = {"allow_extra_args": True, "ignore_unknown_options": True}


@app.command(name="status", context_settings=_PASSTHROUGH, add_help_option=False)
def status_command(ctx: typer.Context) -> None:
    """List running Codex/Claude/Cursor/OpenCode processes of this user (read-only).

    Arguments are passed unchanged to the observability parser (``--json``,
    ``--help``); identity is pid+start ticks, never busy/idle inference.
    """
    raise typer.Exit(code=observability_main(["status", *ctx.args], prog="devxkit agent"))


@app.command(name="tail", context_settings=_PASSTHROUGH, add_help_option=False)
def tail_command(ctx: typer.Context) -> None:
    """Print visible assistant messages of a codex/claude/opencode session (read-only).

    ``devxkit agent tail codex [--latest | --pid PID | --session ID] [--lines N]
    [--follow-log] [--no-follow] [--timeout S]``; see ``devxkit agent tail --help``.
    Exit: 0 ok, 2 usage, 3 unresolved/ambiguous, 4 follow timeout.
    """
    raise typer.Exit(code=observability_main(["tail", *ctx.args], prog="devxkit agent"))


@app.command(name="doctor")
def doctor_command() -> None:
    """Report whether the current repo is ready for devxkit agent workflows."""
    report = build_doctor_report(Path.cwd())
    typer.echo(render_doctor_report(report), nl=False)
    if report.exit_code:
        raise typer.Exit(code=report.exit_code)


@app.command(name="capabilities")
def capabilities_command(json_output: JSON_OUTPUT_OPTION = False) -> None:
    """List agent-facing MCP, CLI, skill, and policy capabilities."""
    try:
        catalog = build_capabilities(Path.cwd())
        rendered = (
            render_capabilities_json(catalog) if json_output else render_capabilities(catalog)
        )
        typer.echo(rendered, nl=False)
    except (CapabilitiesError, DotfilesRootError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="inventory")
def inventory_command(json_output: JSON_OUTPUT_OPTION = False) -> None:
    """Summarize harness offerings for the current repository (read-only)."""
    try:
        inventory = build_inventory(Path.cwd())
        rendered = render_inventory_json(inventory) if json_output else render_inventory(inventory)
        typer.echo(rendered, nl=False)
    except OSError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="preflight")
def preflight_command(
    local_only: Annotated[
        bool,
        typer.Option(
            "--local-only",
            help="Skip GitHub PR lookup; report local Git identity only.",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Report read-only Git workspace identity for isolated agent orientation."""
    try:
        report = build_preflight_report(Path.cwd(), local_only=local_only)
        rendered = render_preflight_json(report) if json_output else render_preflight(report)
        typer.echo(rendered, nl=False)
    except (PreflightError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="postflight")
def postflight_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    local_only: Annotated[
        bool,
        typer.Option(
            "--local-only",
            help="Skip GitHub queries; summarize local HEAD/gates/PR body only.",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Summarize exact HEAD plus existing validation/PR facts (read-only)."""
    try:
        report = build_postflight_report(
            Path.cwd(),
            issue_number,
            local_only=local_only,
        )
        rendered = render_postflight_json(report) if json_output else render_postflight(report)
        typer.echo(rendered, nl=False)
    except (PreflightError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="validate")
def validate_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    request_closure: Annotated[
        bool,
        typer.Option(
            "--request-closure",
            help=(
                "After PASS, signal the Git-writable resident Herdr bridge to perform "
                "bounded delivery closure."
            ),
        ),
    ] = False,
) -> None:
    """Run configured validation commands for a prepared slice."""
    try:
        existing = read_closure_request(Path.cwd(), issue_number)
        if existing is not None:
            typer.echo(render_closure_result(existing), nl=False)
            return
        _emit_workspace_devxkit_notice(f"validate {issue_number}")
        report = validate_slice(Path.cwd(), issue_number)
        typer.echo(render_validation_report(report), nl=False)
        exit_code = validation_exit_code(report)
        if exit_code:
            raise typer.Exit(code=exit_code)
        should_request_closure = request_closure
        if not request_closure:
            probe = probe_git_metadata_writability(Path.cwd())
            if probe.writable:
                typer.echo("Git metadata: writable (continuing the normal Git delivery path)")
            else:
                typer.echo(f"Git metadata: unavailable ({probe.detail})")
                should_request_closure = True
        if should_request_closure:
            evidence_path = write_validation_evidence(Path.cwd(), report)
            typer.echo(f"Validation evidence: {evidence_path}")
            result = create_closure_request(Path.cwd(), issue_number)
            typer.echo(render_closure_result(result), nl=False)
    except (ClosureError, ValidationError, GitHubCliError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="run")
def run_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    backend: Annotated[
        str | None, typer.Option("--backend", help="Backend name from the registry.")
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Build and print a backend run plan without executing it."),
    ] = False,
    confirm: Annotated[
        bool,
        typer.Option("--confirm", help="Confirm real backend execution."),
    ] = False,
    allow_costly_backend: Annotated[
        bool,
        typer.Option(
            "--allow-costly-backend",
            help="Allow real execution of costly/manual backends such as cursor.",
        ),
    ] = False,
) -> None:
    """Run an external BUILD backend for a prepared slice."""
    _run_backend_command(
        issue_number,
        backend,
        role="build",
        dry_run=dry_run,
        confirm=confirm,
        allow_costly_backend=allow_costly_backend,
    )


@ops_app.command(name="run")
def ops_run_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    backend: Annotated[
        str | None, typer.Option("--backend", help="Backend name from the registry.")
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Build and print a backend run plan without executing it."),
    ] = False,
    confirm: Annotated[
        bool,
        typer.Option("--confirm", help="Confirm real backend execution."),
    ] = False,
    allow_costly_backend: Annotated[
        bool,
        typer.Option(
            "--allow-costly-backend",
            help="Allow real execution of costly/manual backends such as cursor.",
        ),
    ] = False,
) -> None:
    """Run an external OPS backend for a prepared slice."""
    _run_backend_command(
        issue_number,
        backend,
        role="ops",
        dry_run=dry_run,
        confirm=confirm,
        allow_costly_backend=allow_costly_backend,
    )


def _run_backend_command(
    issue_number: int,
    backend: str | None,
    *,
    role: BackendRole,
    dry_run: bool,
    confirm: bool,
    allow_costly_backend: bool = False,
) -> None:
    try:
        plan = build_run_plan(Path.cwd(), issue_number, backend, role=role)
        if dry_run:
            typer.echo(render_run_plan(plan, dry_run=True), nl=False)
            if not plan.preflight_ok:
                raise typer.Exit(code=1)
            return

        if plan.confirmation_required and not confirm:
            typer.echo(render_run_plan(plan, dry_run=False), nl=False)
            typer.echo(f"ERROR: {_confirmation_error_text(plan)}", err=True)
            raise typer.Exit(code=1)

        if role == "ops":
            typer.echo(
                "ERROR: real OPS backend execution is not implemented yet; use --dry-run",
                err=True,
            )
            raise typer.Exit(code=1)

        if plan.backend.name != "cursor":
            typer.echo(
                "ERROR: real execution is only implemented for cursor; use --dry-run",
                err=True,
            )
            raise typer.Exit(code=1)

        if plan.costly_backend_opt_in_required and not allow_costly_backend:
            plan.log_dir.mkdir(parents=True, exist_ok=True)
            _write_blocked_costly_backend_run(
                plan=plan,
                pre_run_dirty=working_tree_dirty(plan.root),
                stdout_log=plan.log_dir / "stdout.log",
                stderr_log=plan.log_dir / "stderr.log",
                agent_run_json=plan.log_dir / "agent-run.json",
                confirmed=confirm,
                allow_costly_backend=allow_costly_backend,
            )
            typer.echo(f"ERROR: {_costly_backend_block_message(plan)}", err=True)
            raise typer.Exit(code=1)

        result = execute_run(
            Path.cwd(),
            issue_number,
            plan.backend.name,
            role=role,
            confirmed=confirm,
            allow_costly_backend=allow_costly_backend,
        )
        typer.echo(render_run_result(result), nl=False)
    except (AgentConfigError, GitHubCliError, RunError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


def _confirmation_error_text(plan) -> str:
    command = (
        f"devxkit agent ops run {plan.issue_number} --backend {plan.backend.name} --confirm"
        if plan.role == "ops"
        else f"devxkit agent run {plan.issue_number} --backend {plan.backend.name} --confirm"
    )
    lines = [
        "Real backend execution requires explicit confirmation.",
        "",
        "Re-run with:",
        f"  {command}",
    ]
    if plan.api_key_confirmation_required:
        lines.extend(
            [
                "",
                "This backend may use API-key-backed credits if configured.",
            ]
        )
    return "\n".join(lines)


@slice_app.command(name="issue")
def issue_command(
    title: Annotated[
        str | None,
        typer.Option("--title", help="Issue title. Inferred from the handoff when omitted."),
    ] = None,
    from_clipboard: Annotated[
        bool,
        typer.Option("--from-clipboard", help="Read the handoff body from the clipboard."),
    ] = False,
    handoff: Annotated[
        Path | None,
        typer.Option("--handoff", exists=True, dir_okay=False, readable=True, help="Handoff file."),
    ] = None,
    body: Annotated[
        str | None,
        typer.Option("--body", help="Handoff body text, or '-' to read stdin."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and preview without creating a GitHub issue."),
    ] = False,
    skills: Annotated[
        str | None,
        typer.Option(
            "--skills",
            help="Comma-separated required skill ids (validated against devxkit skills discovery).",
        ),
    ] = None,
) -> None:
    """Create a GitHub issue from a compact handoff."""
    try:
        handoff_body = _read_body(
            from_clipboard=from_clipboard,
            handoff=handoff,
            body=body,
        )
        root = git_root(Path.cwd())
        cli_skills = _parse_cli_skills(skills)
        parsed = parse_handoff(handoff_body, title=title)
        project_enabled = load_project_enabled_skills(root)
        merged_skills = merge_required_skills(
            project_enabled,
            parsed.required_skills,
            cli_skills,
        )
        if merged_skills:
            resolve_required_skills(root, merged_skills)
        issue_body = append_required_skills_section(parsed.body, merged_skills)
        parsed = ParsedHandoff(
            title=parsed.title,
            body=issue_body,
            technical_brief=parsed.technical_brief,
            director_contract=parsed.director_contract,
            implementer_handoff=parsed.implementer_handoff,
            acceptance_criteria=parsed.acceptance_criteria,
            stop_conditions=parsed.stop_conditions,
            required_skills=merged_skills,
        )
        if dry_run:
            _render_issue_dry_run(parsed.title, merged_skills)
            return
        config = load_agent_config(root)
        number = create_issue(
            root,
            title=parsed.title,
            body=parsed.body,
            labels=config.github_issue.labels,
            assignees=config.github_issue.assignees,
            milestone=config.github_issue.milestone,
            strict_labels=config.github_issue.labels_strict,
            label_catalog=config.github_labels.catalog,
            create_missing_labels=config.github_labels.create_missing,
            project=config.github_project,
        )
    except (
        AgentConfigError,
        ClipboardError,
        HandoffError,
        GitHubCliError,
        OSError,
        SkillsConfigError,
        SkillsError,
    ) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(f"Created issue #{number}")
    typer.echo("")
    typer.echo("Next command:")
    typer.echo(f"devxkit agent slice prepare {number}")


@slice_app.command(name="prepare")
def prepare_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    skills: Annotated[
        str | None,
        typer.Option(
            "--skills",
            help="Comma-separated required skill ids merged with handoff Required skills block.",
        ),
    ] = None,
    force_pr_body: Annotated[
        bool,
        typer.Option(
            "--force-pr-body",
            help="Regenerate pr-body.md from the template even when an edited body exists.",
        ),
    ] = False,
) -> None:
    """Prepare local runtime artifacts for an open GitHub issue."""
    try:
        root = git_root(Path.cwd())
        cli_skills = _parse_cli_skills(skills)
        issue = view_issue(root, issue_number)
        config = load_agent_config(root)
        prepared = prepare_slice(
            root,
            issue,
            config=config,
            required_skills=cli_skills,
            force_pr_body=force_pr_body,
        )
    except (
        AgentConfigError,
        GitHubCliError,
        HandoffError,
        SkillsConfigError,
        SkillsError,
        ValueError,
        OSError,
    ) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(f"Prepared issue #{issue_number}: {prepared.run_dir}")
    typer.echo(f"Expected branch: {prepared.metadata.target_branch}")
    typer.echo("")
    typer.echo("Next:")
    typer.echo(f"  devxkit agent slice start {issue_number}")
    typer.echo(
        "  (prepare writes artifacts only; start performs the explicit Git branch transition)"
    )
    _emit_workspace_devxkit_notice(f"slice prepare {issue_number}")
    if prepared.pr_body_message:
        typer.echo(prepared.pr_body_message)
    if prepared.gitignore_warning:
        typer.echo(f"WARN: {prepared.gitignore_warning}", err=True)


@slice_app.command(name="start")
def start_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Preview slice start without changing Git or files."),
    ] = False,
    stash: Annotated[
        bool,
        typer.Option(
            "--stash",
            help="Stash tracked and untracked changes with git stash push -u before starting.",
        ),
    ] = False,
) -> None:
    """Prepare if needed and switch to the expected feature branch."""
    try:
        root = git_root(Path.cwd())
        plan = start_slice(root, issue_number, dry_run=dry_run, stash=stash)
        _render_slice_start_plan(plan, dry_run=dry_run)
        _emit_workspace_devxkit_notice(f"slice start {issue_number}")
    except (
        AgentConfigError,
        GitHubCliError,
        HandoffError,
        MetadataError,
        SliceStartError,
        ValueError,
        OSError,
    ) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@ops_app.command(name="pr-create")
def pr_create_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and preview without creating a GitHub PR."),
    ] = False,
) -> None:
    """Create a PR for an implemented prepared slice."""
    try:
        if dry_run:
            plan = build_pr_create_plan(Path.cwd(), issue_number)
            _render_pr_dry_run(plan)
            return
        url = create_pr_for_issue(Path.cwd(), issue_number)
    except (GitHubCliError, MetadataError, PrCreateError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(url or f"Created PR for issue #{issue_number}")


@ops_app.command(name="delivery-publish")
def delivery_publish_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    body_file: Annotated[
        Path,
        typer.Option(
            "--body-file",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="Completed Implementer Delivery Pack v1 Markdown file.",
        ),
    ],
) -> None:
    """Publish the canonical Delivery Pack for the exact remote Draft PR HEAD."""
    try:
        result = publish_delivery_pack(Path.cwd(), issue_number, body_file)
    except (GitHubCliError, MetadataError, PublicationError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Delivery Pack {result.action}: comment {result.comment_id}")
    typer.echo(f"HEAD: {result.head}")
    typer.echo(f"BRANCH: {result.branch}")
    typer.echo(f"STATUS: {result.status}")


@ops_app.command(name="pr-report")
def pr_report_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    local_only: Annotated[
        bool,
        typer.Option(
            "--local-only",
            help="Report local slice state only; skip read-only GitHub PR queries.",
        ),
    ] = False,
    pr_number: Annotated[
        int | None,
        typer.Option(
            "--pr",
            min=1,
            help="Explicit PR number to report on (preferred for post-merge reports).",
        ),
    ] = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Print a factual PR status report without mutating GitHub."""
    try:
        report = build_pr_report(
            Path.cwd(),
            issue_number,
            local_only=local_only,
            pr_number=pr_number,
        )
        if json_output:
            typer.echo(render_pr_report_json(report), nl=False)
            return
        _render_pr_report(report)
    except (GitHubCliError, MetadataError, PrCreateError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


def _read_body(*, from_clipboard: bool, handoff: Path | None, body: str | None) -> str:
    sources = sum((from_clipboard, handoff is not None, body is not None))
    if sources != 1:
        raise HandoffError("choose exactly one body source: --from-clipboard, --handoff, or --body")
    if from_clipboard:
        return read_clipboard()
    if handoff is not None:
        return handoff.read_text(encoding="utf-8")
    if body == "-":
        return sys.stdin.read()
    return body or ""


def _parse_cli_skills(value: str | None) -> tuple[str, ...]:
    return parse_skills_csv(value)


def _emit_workspace_devxkit_notice(agent_command: str) -> None:
    try:
        root = git_root(Path.cwd())
    except GitHubCliError:
        return
    state = detect_workspace_devxkit_state(root)
    for line in format_workspace_devxkit_notice(state, agent_command=agent_command):
        typer.echo(line)


def _render_issue_dry_run(title: str, required_skills: tuple[str, ...] = ()) -> None:
    typer.echo("Dry run: would create GitHub issue")
    typer.echo("")
    typer.echo("Title:")
    typer.echo(title)
    if required_skills:
        typer.echo("")
        typer.echo("Required skills:")
        for skill_id in required_skills:
            typer.echo(f"- {skill_id}")
    typer.echo("")
    typer.echo("Body:")
    typer.echo("valid handoff detected")
    typer.echo("")
    typer.echo("Next command after real issue creation:")
    typer.echo("devxkit agent slice prepare <issue-number>")


def _render_slice_start_plan(plan, *, dry_run: bool) -> None:
    prefix = "Dry run: would start slice" if dry_run else "Started slice"
    typer.echo(prefix)
    typer.echo("")
    typer.echo(f"Would prepare slice: {'yes' if plan.would_prepare else 'no'}")
    typer.echo("")
    typer.echo("Base branch:")
    typer.echo(plan.base_branch)
    typer.echo("")
    typer.echo("Target branch:")
    typer.echo(plan.target_branch)
    if plan.would_create_tracking_branch:
        typer.echo("")
        typer.echo(f"Feature branch not present locally; origin/{plan.target_branch} exists.")
        typer.echo("Would create local tracking branch from remote feature tip.")
    typer.echo("")
    typer.echo(f"Would checkout base: {'yes' if plan.would_checkout_base else 'no'}")
    typer.echo(f"Would pull --ff-only: {'yes' if plan.would_pull_ff_only else 'no'}")
    typer.echo(f"Would create branch: {'yes' if plan.would_create_branch else 'no'}")
    typer.echo(
        f"Would create tracking branch: {'yes' if plan.would_create_tracking_branch else 'no'}"
    )
    typer.echo(f"Would checkout target: {'yes' if plan.would_checkout_target else 'no'}")
    typer.echo("")
    typer.echo("Runs dir:")
    typer.echo(str(plan.run_dir))
    typer.echo("")
    typer.echo(f"Next: open {plan.run_dir / 'builder-prompt.md'}")


def _render_pr_dry_run(plan) -> None:
    typer.echo("Dry run: would create GitHub PR")
    typer.echo("")
    typer.echo("Issue:")
    typer.echo(f"#{plan.issue_number}")
    typer.echo("")
    typer.echo("PR mode:")
    typer.echo("Draft (enforced)")
    typer.echo("")
    typer.echo("Base branch:")
    typer.echo(plan.base_branch)
    typer.echo("")
    typer.echo("Current branch:")
    typer.echo(plan.current_branch)
    typer.echo("")
    typer.echo("Branch pushed:")
    typer.echo("yes" if plan.branch_pushed else "no")
    if not plan.branch_pushed:
        typer.echo("")
        typer.echo("Push command:")
        typer.echo(plan.push_command)
    typer.echo("")
    typer.echo("Body file:")
    typer.echo(str(plan.body_file.relative_to(plan.root)))
    typer.echo("")
    typer.echo("PR body status:")
    typer.echo("READY" if plan.body_status.ready else "NOT READY")
    typer.echo("")
    typer.echo("Closes issue:")
    if plan.body_status.has_close_marker:
        typer.echo("yes (already in pr-body.md)")
    elif plan.body_status.will_append_close_marker:
        typer.echo(f"yes (will append Closes #{plan.issue_number})")
    else:
        typer.echo("no")
    if plan.body_status.issues:
        typer.echo("")
        typer.echo("PR body issues:")
        for issue in plan.body_status.issues:
            typer.echo(f"- {issue}")
    typer.echo("")
    typer.echo("Can create PR:")
    typer.echo("yes" if plan.can_create_pr else "no")
    if plan.create_pr_blockers:
        typer.echo("")
        typer.echo("Reason:")
        for blocker in plan.create_pr_blockers:
            typer.echo(f"- {blocker}")
    typer.echo("")
    typer.echo("Next command:")
    if plan.can_create_pr:
        typer.echo(f"devxkit agent ops pr-create {plan.issue_number}")
    elif not plan.branch_pushed:
        typer.echo(plan.push_command)
    else:
        typer.echo(f"edit {plan.body_file.relative_to(plan.root)}, then rerun --dry-run")


def _render_pr_report(report: PrReport) -> None:
    root = report.root
    typer.echo("PR status report (read-only)")
    if report.github_skipped:
        typer.echo("GitHub queries: skipped (--local-only; no gh calls made)")
    typer.echo("")
    typer.echo("Issue:")
    typer.echo(f"#{report.issue_number} {report.title}")
    typer.echo("")
    typer.echo("Base branch:")
    typer.echo(report.base_branch)
    typer.echo("")
    typer.echo("Current branch:")
    typer.echo(report.current_branch)
    typer.echo("")
    typer.echo("Local changes vs base:")
    typer.echo("yes" if report.has_local_changes else "no")
    typer.echo("")
    typer.echo("Body file:")
    typer.echo(str(report.body_file.relative_to(root)))
    if report.body_status is not None:
        typer.echo("")
        typer.echo("PR body status:")
        typer.echo("READY" if report.body_status.ready else "NOT READY")
        typer.echo("")
        typer.echo("Closes issue:")
        if report.body_status.has_close_marker:
            typer.echo("yes (already in pr-body.md)")
        elif report.body_status.will_append_close_marker:
            typer.echo(f"yes (will append Closes #{report.issue_number})")
        else:
            typer.echo("no")
        if report.body_status.issues:
            typer.echo("")
            typer.echo("PR body issues:")
            for issue in report.body_status.issues:
                typer.echo(f"- {issue}")
    typer.echo("")
    typer.echo("Can create PR:")
    typer.echo("yes" if report.can_create_pr else "no")
    if report.local_errors:
        typer.echo("")
        typer.echo("Local validation notes:")
        for error in report.local_errors:
            typer.echo(f"- {error}")
    typer.echo("")
    if report.github_skipped:
        typer.echo("GitHub PR:")
        typer.echo("skipped (--local-only)")
    elif report.github_pr is None:
        typer.echo("GitHub PR:")
        typer.echo(format_missing_pr_reason(report.pr_resolution))
    else:
        pr = report.github_pr
        typer.echo("GitHub PR:")
        typer.echo(f"#{pr.number} {pr.url}")
        typer.echo("")
        typer.echo("PR state:")
        typer.echo(pr.state)
        typer.echo("")
        typer.echo("Merge state:")
        typer.echo(pr.merge_state_status)
        typer.echo("")
        typer.echo("Draft:")
        typer.echo("yes" if pr.is_draft else "no")
        if pr.checks:
            typer.echo("")
            typer.echo("Checks:")
            for check in pr.checks:
                typer.echo(f"- {check.name}: {check.state}")
    if report.backend_usage is not None:
        usage = report.backend_usage
        typer.echo("")
        typer.echo("Backend usage")
        typer.echo(f"  Backend: {usage.backend}")
        if usage.status is not None:
            typer.echo(f"  Status: {usage.status}")
        typer.echo(f"  Source: {usage.source.relative_to(root)}")
        typer.echo(f"  Input tokens: {format_token_count(usage.input_tokens)}")
        typer.echo(f"  Output tokens: {format_token_count(usage.output_tokens)}")
        typer.echo(f"  Cache read tokens: {format_token_count(usage.cache_read_tokens)}")
        typer.echo(f"  Cache write tokens: {format_token_count(usage.cache_write_tokens)}")
        typer.echo(f"  Duration: {format_duration_seconds(usage.duration_ms)}")
        typer.echo(f"  API duration: {format_duration_seconds(usage.duration_api_ms)}")
        typer.echo("  Monetary cost: not calculated")
    scorecard = build_scorecard(report)
    typer.echo("")
    typer.echo(format_scorecard_section(scorecard))
    typer.echo("")
    typer.echo(format_merge_ready_verdict(report.merge_ready))
