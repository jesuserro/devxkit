"""CLI surface for Director Delivery Pack callback verification and bind."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION, render_json
from .callback import (
    EXIT_ERROR,
    CallbackError,
    read_event_file,
    render_callback_decision,
    verify_delivery_pack_callback,
)
from .director_ready import DirectorReadyError, publish_director_ready_signal
from .github import GitHubCliError

app = typer.Typer(
    help="Verify Delivery Pack callbacks and bind the director-ready wakeup signal.",
    no_args_is_help=True,
)


@app.command(name="verify")
def verify_command(
    event_file: Annotated[
        Path,
        typer.Option(
            "--event-file",
            help="GitHub issue_comment event JSON path, or '-' for stdin.",
            allow_dash=True,
        ),
    ],
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Verify a Delivery Pack issue_comment event against durable GitHub state.

    Exit codes (automation contract):
    - 0 DIRECTOR_READY
    - 2 IGNORE (non-candidate)
    - 3 BLOCKED (candidate failed durable checks)
    - 1 verifier/infrastructure error
    """
    try:
        raw = read_event_file(event_file)
        decision = verify_delivery_pack_callback(Path.cwd(), raw)
        typer.echo(render_callback_decision(decision, json_output=json_output), nl=False)
        raise typer.Exit(code=decision.exit_code)
    except CallbackError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=EXIT_ERROR) from None
    except (GitHubCliError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=EXIT_ERROR) from None


@app.command(name="bind")
def bind_command(
    event_file: Annotated[
        Path,
        typer.Option(
            "--event-file",
            help="GitHub issue_comment event JSON path, or '-' for stdin.",
            allow_dash=True,
        ),
    ],
    json_output: JSON_OUTPUT_OPTION = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Verify only; do not create or update the director-ready signal.",
        ),
    ] = False,
) -> None:
    """Verify a Delivery Pack event and publish the director-ready signal when ready.

    Exit codes mirror ``verify``:
    - 0 DIRECTOR_READY (signal created/updated/unchanged, or dry-run)
    - 2 IGNORE
    - 3 BLOCKED
    - 1 error

    On IGNORE/BLOCKED no GitHub mutation occurs. Only DIRECTOR_READY may create
    or update the single ``<!-- dil-director-ready:v1 -->`` comment.
    """
    try:
        raw = read_event_file(event_file)
        decision = verify_delivery_pack_callback(Path.cwd(), raw)
        payload: dict = {"decision": decision.to_dict()}
        if decision.decision == "DIRECTOR_READY" and not dry_run:
            result = publish_director_ready_signal(Path.cwd(), decision)
            payload["signal"] = {
                "pr_number": result.pr_number,
                "comment_id": result.comment_id,
                "action": result.action,
                "repository": result.repository,
                "head": result.head,
                "delivery_pack_comment_id": result.delivery_pack_comment_id,
            }
        elif decision.decision == "DIRECTOR_READY" and dry_run:
            payload["signal"] = {"action": "dry_run"}
        if json_output:
            typer.echo(render_json(payload, sort_keys=True), nl=False)
        else:
            typer.echo(render_callback_decision(decision, json_output=False), nl=False)
            signal = payload.get("signal")
            if isinstance(signal, dict):
                action = signal.get("action", "unknown")
                typer.echo(f"signal_action: {action}")
                if "comment_id" in signal:
                    typer.echo(f"signal_comment_id: {signal['comment_id']}")
        raise typer.Exit(code=decision.exit_code)
    except CallbackError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=EXIT_ERROR) from None
    except DirectorReadyError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=EXIT_ERROR) from None
    except (GitHubCliError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=EXIT_ERROR) from None
