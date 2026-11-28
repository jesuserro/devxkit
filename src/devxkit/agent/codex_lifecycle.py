"""Read and classify bounded Codex app-server / session lifecycle evidence."""

from __future__ import annotations

import json
import os
import select
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, cast

from .execution_contract import INTERRUPTION_SCHEMA_VERSION, InterruptionClassification

# Official Codex codes appear in two stable forms:
# - app-server JSON: camelCase ``usageLimitExceeded`` / ``rateLimitExceeded``
# - persisted task_complete events: snake_case ``usage_limit_exceeded`` / ``rate_limit_exceeded``
CODEX_QUOTA_ERROR_CODES = {
    "usageLimitExceeded": "quota_exhausted",
    "usage_limit_exceeded": "quota_exhausted",
    "rateLimitExceeded": "rate_limited",
    "rate_limit_exceeded": "rate_limited",
}
CODEX_EVIDENCE_SOURCE_THREAD = "codex_app_server.thread_read.turn_error"
CODEX_EVIDENCE_SOURCE_TASK_COMPLETE = "codex_session.task_complete.codex_error_info"


class CodexLifecycleError(RuntimeError):
    """The supported Codex lifecycle protocol could not be read safely."""


def classify_codex_interruption(
    payload: Mapping[str, Any], *, observed_at: str | None = None
) -> InterruptionClassification:
    """Classify only exact Codex quota/rate-limit interruption codes.

    Accepts official app-server ``thread/read`` turns and persisted
    ``task_complete`` event shapes. Account usage/rate-limit snapshots are
    deliberately ignored: approaching a limit is informational and does not
    prove that execution was interrupted.
    """
    timestamp = observed_at or datetime.now(UTC).isoformat()
    code, evidence_source, details = _extract_quota_error(payload)
    classification = CODEX_QUOTA_ERROR_CODES.get(code) if code else None
    if classification is None:
        return InterruptionClassification(
            schema_version=INTERRUPTION_SCHEMA_VERSION,
            classification="unclassified",
            evidence_source=evidence_source or CODEX_EVIDENCE_SOURCE_THREAD,
            evidence_details={},
            fallback_eligible=False,
            observed_at=timestamp,
        )
    return InterruptionClassification(
        schema_version=INTERRUPTION_SCHEMA_VERSION,
        classification=cast(Any, classification),
        evidence_source=evidence_source or CODEX_EVIDENCE_SOURCE_THREAD,
        evidence_details=details,
        fallback_eligible=True,
        observed_at=timestamp,
    )


def read_codex_lifecycle(
    thread_id: str,
    *,
    cwd: Path,
    timeout_seconds: float = 10.0,
    command: Sequence[str] = ("codex", "app-server", "--stdio"),
    codex_home: Path | None = None,
) -> dict[str, Any]:
    """Prefer app-server ``thread/read``; fall back to persisted session rollout."""
    try:
        return read_codex_thread(
            thread_id,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
            command=command,
        )
    except (CodexLifecycleError, OSError, subprocess.SubprocessError):
        return read_codex_session_rollout(thread_id, codex_home=codex_home)


def read_codex_thread(
    thread_id: str,
    *,
    cwd: Path,
    timeout_seconds: float = 10.0,
    command: Sequence[str] = ("codex", "app-server", "--stdio"),
) -> dict[str, Any]:
    """Read one persisted thread through the official Codex app-server protocol."""
    if not thread_id.strip():
        raise CodexLifecycleError("Codex thread id is empty")
    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    if process.stdin is None or process.stdout is None:
        process.kill()
        raise CodexLifecycleError("Codex app-server stdio is unavailable")
    deadline = time.monotonic() + timeout_seconds
    try:
        _send_json(
            process.stdin,
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "devxkit-dil", "version": "1"},
                    "capabilities": None,
                },
            },
        )
        _read_response(process.stdout, request_id=1, deadline=deadline)
        _send_json(process.stdin, {"method": "initialized"})
        _send_json(
            process.stdin,
            {
                "id": 2,
                "method": "thread/read",
                "params": {"threadId": thread_id, "includeTurns": True},
            },
        )
        response = _read_response(process.stdout, request_id=2, deadline=deadline)
        if "error" in response:
            raise CodexLifecycleError("Codex thread/read returned an error")
        return response
    finally:
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)


def read_codex_session_rollout(thread_id: str, *, codex_home: Path | None = None) -> dict[str, Any]:
    """Read the latest persisted Codex ``task_complete`` error for a session id."""
    if not thread_id.strip():
        raise CodexLifecycleError("Codex thread id is empty")
    home = codex_home or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    sessions = home / "sessions"
    if not sessions.is_dir():
        raise CodexLifecycleError("Codex sessions directory is unavailable")
    matches = sorted(sessions.rglob(f"rollout-*-{thread_id}.jsonl"))
    if not matches:
        raise CodexLifecycleError(f"Codex session rollout not found for {thread_id}")
    path = matches[-1]
    events: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                payload = item.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "task_complete":
                    events.append(payload)
                elif item.get("type") == "task_complete":
                    events.append(item)
    except OSError as error:
        raise CodexLifecycleError(f"unable to read Codex session rollout: {error}") from error
    if not events:
        raise CodexLifecycleError("Codex session rollout has no task_complete events")
    return {"result": {"thread": {"id": thread_id, "events": events}}}


def _extract_quota_error(
    payload: Mapping[str, Any],
) -> tuple[str | None, str | None, dict[str, Any]]:
    turns = _thread_turns(payload)
    if turns:
        latest = turns[-1]
        status = latest.get("status")
        error = latest.get("error") if isinstance(latest.get("error"), Mapping) else None
        code = _error_code(error) if isinstance(error, Mapping) else None
        if status == "failed" and code in CODEX_QUOTA_ERROR_CODES:
            return (
                code,
                CODEX_EVIDENCE_SOURCE_THREAD,
                {"codex_error_info": code, "turn_status": status},
            )

    for event in reversed(_thread_events(payload)):
        if event.get("type") != "task_complete":
            continue
        error = event.get("error") if isinstance(event.get("error"), Mapping) else None
        code = _error_code(error) if isinstance(error, Mapping) else None
        if code in CODEX_QUOTA_ERROR_CODES:
            return (
                code,
                CODEX_EVIDENCE_SOURCE_TASK_COMPLETE,
                {"codex_error_info": code, "event_type": "task_complete"},
            )

    # Bare task_complete envelopes used by fixtures and direct evidence.
    if payload.get("type") == "task_complete":
        error = payload.get("error") if isinstance(payload.get("error"), Mapping) else None
        code = _error_code(error) if isinstance(error, Mapping) else None
        if code in CODEX_QUOTA_ERROR_CODES:
            return (
                code,
                CODEX_EVIDENCE_SOURCE_TASK_COMPLETE,
                {"codex_error_info": code, "event_type": "task_complete"},
            )
    return None, None, {}


def _error_code(error: Mapping[str, Any] | None) -> str | None:
    if error is None:
        return None
    for key in ("codexErrorInfo", "codex_error_info"):
        value = error.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _thread_turns(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result = payload.get("result")
    thread = result.get("thread") if isinstance(result, Mapping) else None
    turns = thread.get("turns") if isinstance(thread, Mapping) else None
    if not isinstance(turns, list):
        return []
    return [item for item in turns if isinstance(item, Mapping)]


def _thread_events(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result = payload.get("result")
    thread = result.get("thread") if isinstance(result, Mapping) else None
    if not isinstance(thread, Mapping):
        return []
    events = thread.get("events")
    if isinstance(events, list):
        return [item for item in events if isinstance(item, Mapping)]
    return []


def _send_json(stream: IO[str], payload: Mapping[str, Any]) -> None:
    stream.write(json.dumps(payload, separators=(",", ":")) + "\n")
    stream.flush()


def _read_response(stream: IO[str], *, request_id: int, deadline: float) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CodexLifecycleError(f"Codex app-server response {request_id} timed out")
        ready, _, _ = select.select([stream], [], [], remaining)
        if not ready:
            raise CodexLifecycleError(f"Codex app-server response {request_id} timed out")
        line = stream.readline()
        if not line:
            raise CodexLifecycleError("Codex app-server closed before responding")
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("id") == request_id:
            return payload
