"""Private owner-only SQLite event ledger and poll checkpoints.

The ledger lives outside the worktree under the XDG state directory, is owned
by the current user, and is never readable or writable by group/others. All
recorded state changes happen inside explicit ``BEGIN IMMEDIATE`` transactions,
so a crash at any point leaves the previous consistent state. Event identity is
the deterministic ``event_id``; replaying the same observation dedupes.

Ledger schema 2 keys checkpoints by ``(source, repo)`` so multi-repository
polls never overwrite each other. There is no migration from the unreleased
schema-1 candidate: an incompatible ledger is refused explicitly.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devxkit.ci import runner as ci_runner

from .models import EventRow, SourceOutcome

LEDGER_SCHEMA_VERSION = 2
_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    repo TEXT NOT NULL,
    identity TEXT NOT NULL,
    state TEXT NOT NULL,
    title TEXT,
    evidence TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT,
    action TEXT,
    action_evidence TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS checkpoints (
    source TEXT NOT NULL,
    repo TEXT NOT NULL,
    last_poll_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT,
    PRIMARY KEY (source, repo)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class LedgerError(RuntimeError):
    """The ledger is unsafe, unreadable, missing or incompatible; nothing was written."""

    def __init__(self, reasons: list[str], *, retryable: bool = False) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.retryable = retryable


def read_error(error: sqlite3.Error) -> LedgerError:
    """Transient SQLite writer contention can be retried by a bounded observer."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return LedgerError(
        [f"ledger_error: {error}"], retryable=code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    )


@contextlib.contextmanager
def private_umask() -> Generator[None, None, None]:
    """Ensure SQLite creates only owner-readable files (db, journals)."""
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def default_ledger_base() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
    return base / "devxkit" / "events"


def ledger_path(base: Path, root: Path) -> Path:
    return base.expanduser().absolute() / ci_runner.repo_key(root) / "ledger.db"


def checkpoint_key(outcome: SourceOutcome) -> tuple[str, str]:
    """Stable checkpoint key per source scope; unscoped sources use ``-``."""
    return (outcome.source, outcome.repo or "-")


def _require_private_dir(path: Path) -> None:
    try:
        info = os.lstat(path)
    except OSError as error:
        raise LedgerError([f"ledger_dir_unsafe: cannot inspect {path.name}"]) from error
    if not stat.S_ISDIR(info.st_mode):
        raise LedgerError([f"ledger_dir_unsafe: {path.name} is not a real directory"])
    if info.st_uid != os.getuid():
        raise LedgerError([f"ledger_dir_unsafe: {path.name} is not owned by the current user"])
    if info.st_mode & 0o077:
        raise LedgerError([f"ledger_dir_unsafe: {path.name} is accessible to group/others"])


def _private_mkdir(path: Path) -> None:
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    _require_private_dir(path)


def _require_private_file(path: Path, name: str) -> os.stat_result:
    try:
        info = os.lstat(path)
    except OSError as error:
        raise LedgerError([f"ledger_file_unsafe: cannot inspect {name}"]) from error
    if not stat.S_ISREG(info.st_mode):
        raise LedgerError([f"ledger_file_unsafe: {name} must be a regular file"])
    if info.st_uid != os.getuid():
        raise LedgerError([f"ledger_file_unsafe: {name} is not owned by the current user"])
    if info.st_mode & 0o077:
        raise LedgerError([f"ledger_file_unsafe: {name} is accessible to group/others"])
    return info


def _audit_private_files(directory: Path) -> None:
    """Refuse any ledger-adjacent file that is foreign, special or accessible."""
    for entry in sorted(directory.iterdir()):
        _require_private_file(entry, entry.name)


def verify_schema_or_refuse(path: Path, *, timeout: float = 30.0) -> None:
    """Read the meta schema version before any ledger connection is trusted."""
    try:
        with contextlib.closing(
            sqlite3.connect(
                f"{path.absolute().as_uri()}?mode=ro",
                timeout=timeout,
                isolation_level=None,
                uri=True,
            )
        ) as probe:
            tables = {
                str(row[0])
                for row in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            version: str | None = None
            if "meta" in tables:
                row = probe.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()
                version = str(row[0]) if row else None
    except sqlite3.Error as error:
        raise read_error(error) from None
    if not {"events", "checkpoints", "meta"} <= tables:
        raise LedgerError(["ledger_error: unrecognized ledger schema"], retryable=True)
    if version != str(LEDGER_SCHEMA_VERSION):
        raise LedgerError(
            [
                "ledger_incompatible: ledger schema version "
                f"{version or 'unknown'} is not the current {LEDGER_SCHEMA_VERSION}; "
                "this ledger predates the current schema and is not migrated "
                "(remove it or choose a fresh --ledger-dir)"
            ],
            retryable=version is None,
        )


@dataclass(frozen=True, slots=True)
class PendingSelection:
    event_id: str
    source: str
    repo: str
    identity: str
    state: str
    title: str | None
    first_seen_at: str


class Ledger:
    """A private SQLite ledger connection with explicit transactions."""

    def __init__(self, path: Path, conn: sqlite3.Connection, created: bool) -> None:
        self.path = path
        self.conn = conn
        self.created = created

    # ------------------------------------------------------------- opening

    @classmethod
    def open(cls, base: Path, root: Path, *, now: str) -> Ledger:
        """Create or open the private ledger for one worktree root."""
        resolved_base = base.expanduser().absolute().resolve()
        if resolved_base == root or root in resolved_base.parents:
            raise LedgerError(["ledger_dir_unsafe: the ledger must live outside the worktree"])
        path = ledger_path(base, root)
        resolved_base.parent.mkdir(parents=True, exist_ok=True)
        with private_umask():
            _private_mkdir(resolved_base)
            _private_mkdir(resolved_base / ci_runner.repo_key(root))
            _audit_private_files(path.parent)
            created = not path.exists()
            if created:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                os.close(fd)
            _require_private_file(path, "ledger.db")
            if not created:
                # An existing ledger must prove a compatible schema before any
                # writable connection is opened; incompatible ones are refused.
                verify_schema_or_refuse(path)
            try:
                conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
                conn.execute("PRAGMA synchronous=FULL")
                conn.executescript(_LEDGER_SCHEMA)
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(LEDGER_SCHEMA_VERSION),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('created_at', ?)",
                    (now,),
                )
            except sqlite3.Error as error:
                raise LedgerError([f"ledger_error: {error}"]) from None
            _audit_private_files(path.parent)
        return cls(path, conn, created)

    @classmethod
    def open_existing(cls, path: Path, *, timeout: float = 30.0) -> Ledger:
        """Open an existing ledger read-only; refuse missing or unsafe files."""
        if not path.is_file():
            raise LedgerError(["no event ledger for this worktree"])
        # Verify path, file and adjacent files before connecting, then connect
        # with SQLite ``mode=ro`` so a status/dry-run pass cannot write at all.
        _require_private_file(path, "ledger.db")
        _require_private_dir(path.parent)
        _audit_private_files(path.parent)
        verify_schema_or_refuse(path, timeout=timeout)
        try:
            conn = sqlite3.connect(
                f"{path.absolute().as_uri()}?mode=ro",
                timeout=timeout,
                isolation_level=None,
                uri=True,
            )
            conn.execute("PRAGMA query_only=ON")
        except sqlite3.Error as error:
            raise read_error(error) from None
        return cls(path, conn, created=False)

    def close(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self.conn.close()

    # -------------------------------------------------------------- reading

    def has_event(self, event_id: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM events WHERE event_id = ?", (event_id,)).fetchone()
        return row is not None

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) FROM events GROUP BY status").fetchall()
        by_status = {str(status): int(total) for status, total in rows}
        return {
            "total": sum(by_status.values()),
            "pending": by_status.get("pending", 0),
            "processed": by_status.get("processed", 0),
            "error": by_status.get("error", 0),
        }

    def counts_by_source(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT source, status, COUNT(*) FROM events GROUP BY source, status"
        ).fetchall()
        grouped: dict[str, dict[str, int]] = {}
        for source, status, total in rows:
            bucket = grouped.setdefault(str(source), {"total": 0})
            bucket["total"] += int(total)
            bucket[str(status)] = int(total)
        return [
            {
                "source": source,
                "total": counts["total"],
                "pending": counts.get("pending", 0),
                "processed": counts.get("processed", 0),
                "error": counts.get("error", 0),
            }
            for source, counts in sorted(grouped.items())
        ]

    def checkpoints(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT source, repo, last_poll_at, outcome, detail FROM checkpoints "
            "ORDER BY source, repo"
        ).fetchall()
        return [
            {
                "source": str(source),
                "repo": str(repo),
                "last_poll_at": str(at),
                "outcome": str(outcome),
                "detail": str(detail) if detail is not None else None,
            }
            for source, repo, at, outcome, detail in rows
        ]

    def recent_events(self, limit: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT event_id, source, repo, identity, state, title, status, attempts, "
            "action, error, first_seen_at, last_seen_at, processed_at "
            "FROM events ORDER BY last_seen_at DESC, event_id LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def error_events(self, limit: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT event_id, source, repo, identity, state, title, status, attempts, "
            "action, error, first_seen_at, last_seen_at, processed_at "
            "FROM events WHERE status = 'error' ORDER BY last_seen_at DESC, event_id LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | tuple[Any, ...]) -> dict[str, Any]:
        keys = (
            "event_id",
            "source",
            "repo",
            "identity",
            "state",
            "title",
            "status",
            "attempts",
            "action",
            "error",
            "first_seen_at",
            "last_seen_at",
            "processed_at",
        )
        result: dict[str, Any] = {}
        for key, value in zip(keys, row, strict=True):
            if key == "attempts":
                result[key] = int(value)
            elif value is None:
                result[key] = None
            else:
                result[key] = str(value)
        return result

    def pending(self, limit: int) -> list[PendingSelection]:
        rows = self.conn.execute(
            "SELECT event_id, source, repo, identity, state, title, first_seen_at "
            "FROM events WHERE status = 'pending' ORDER BY first_seen_at, event_id LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            PendingSelection(
                str(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3]),
                str(row[4]),
                str(row[5]) if row[5] is not None else None,
                str(row[6]),
            )
            for row in rows
        ]

    def pending_total(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM events WHERE status = 'pending'").fetchone()
        return int(row[0])

    def event_row(self, event_id: str) -> EventRow | None:
        row = self.conn.execute(
            "SELECT event_id, source, repo, identity, state, title, evidence, status, "
            "attempts, error FROM events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            return None
        evidence = _load_json(row[6])
        return EventRow(
            event_id=str(row[0]),
            source=str(row[1]),
            repo=str(row[2]),
            identity=str(row[3]),
            state=str(row[4]),
            title=str(row[5]) if row[5] is not None else None,
            evidence=evidence,
            status=str(row[7]),
            attempts=int(row[8]),
            error=str(row[9]) if row[9] is not None else None,
        )

    def task_receipts(self, repo: str, worker: str, task: int, run_id: str) -> list[EventRow]:
        """Find at most two rows for this exact attempt, enough to detect conflict."""
        prefix = f"{worker}#{task}@"
        rows = self.conn.execute(
            "SELECT event_id FROM events WHERE source = 'worker-receipts' AND repo = ? "
            "AND substr(identity, 1, ?) = ? AND state IN ('ready', 'blocked') "
            "AND json_extract(evidence, '$.run_id') = ? LIMIT 2",
            (repo, len(prefix), prefix, run_id),
        ).fetchall()
        return [row for (event_id,) in rows if (row := self.event_row(event_id)) is not None]

    def processed_receipts(
        self, source: str, repo: str, limit: int = 1000
    ) -> list[tuple[str, str]]:
        """Bounded scan of processed ``(identity, state)`` pairs for one scope."""
        rows = self.conn.execute(
            "SELECT identity, state FROM events WHERE source = ? AND repo = ? "
            "AND state IN ('pass', 'fail') AND status = 'processed' "
            "ORDER BY processed_at DESC LIMIT ?",
            (source, repo, limit),
        ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    # -------------------------------------------------------------- writing

    def record_poll(
        self, outcomes: Sequence[SourceOutcome], *, now: str
    ) -> dict[tuple[str, str], dict[str, int]]:
        """Atomically upsert events and checkpoints for one poll.

        Returns per-outcome counts keyed by ``(source, repo)`` so multi-repo
        polls never overwrite each other and totals stay aggregate. The status
        of existing events is never reset, so replay and restart are idempotent.
        """
        per_outcome: dict[tuple[str, str], dict[str, int]] = {}
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            for outcome in outcomes:
                new = already = 0
                for event in outcome.events:
                    exists = self.conn.execute(
                        "SELECT 1 FROM events WHERE event_id = ?", (event.event_id,)
                    ).fetchone()
                    if exists is None:
                        self.conn.execute(
                            "INSERT INTO events (event_id, source, repo, identity, state, "
                            "title, evidence, first_seen_at, last_seen_at, status) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                            (
                                event.event_id,
                                event.source,
                                event.repo,
                                event.identity,
                                event.state,
                                event.title,
                                _dump_json(event.evidence),
                                now,
                                now,
                            ),
                        )
                        new += 1
                    else:
                        self.conn.execute(
                            "UPDATE events SET last_seen_at = ? WHERE event_id = ?",
                            (now, event.event_id),
                        )
                        already += 1
                source, repo = checkpoint_key(outcome)
                self.conn.execute(
                    "INSERT INTO checkpoints (source, repo, last_poll_at, outcome, detail) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(source, repo) DO UPDATE SET last_poll_at = excluded.last_poll_at, "
                    "outcome = excluded.outcome, detail = excluded.detail",
                    (source, repo, now, outcome.outcome, outcome.detail),
                )
                per_outcome[(source, repo)] = {"new": new, "already_recorded": already}
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise
        return per_outcome

    def mark_processed(
        self, event_id: str, *, action: str, action_evidence: dict[str, Any], now: str
    ) -> None:
        """Inside the caller's transaction: record the handler outcome."""
        self.conn.execute(
            "UPDATE events SET status = 'processed', action = ?, action_evidence = ?, "
            "processed_at = ?, attempts = attempts + 1, error = NULL "
            "WHERE event_id = ? AND status = 'pending'",
            (action, _dump_json(action_evidence), now, event_id),
        )

    def mark_error(self, event_id: str, *, reason: str, attempted: bool) -> None:
        """Inside the caller's transaction: park an event with an explicit error."""
        if attempted:
            self.conn.execute(
                "UPDATE events SET status = 'error', error = ?, attempts = attempts + 1 "
                "WHERE event_id = ? AND status = 'pending'",
                (reason, event_id),
            )
        else:
            self.conn.execute(
                "UPDATE events SET status = 'error', error = ? "
                "WHERE event_id = ? AND status = 'pending'",
                (reason, event_id),
            )

    def bump_attempts(self, event_id: str, *, reason: str, max_attempts: int) -> bool:
        """Count one bounded retry while the event is still pending.

        Returns True when the event is parked as an explicit error. A row that
        is missing or no longer pending (processed or parked concurrently) is
        left untouched, so retries never clobber a settled outcome.
        """
        with transaction(self.conn):
            row = self.conn.execute(
                "SELECT attempts, status FROM events WHERE event_id = ?", (event_id,)
            ).fetchone()
            if row is None or str(row[1]) != "pending":
                return False
            attempts = int(row[0]) + 1
            if attempts >= max_attempts:
                self.conn.execute(
                    "UPDATE events SET attempts = ?, status = 'error', error = ? "
                    "WHERE event_id = ? AND status = 'pending'",
                    (attempts, reason, event_id),
                )
                return True
            self.conn.execute(
                "UPDATE events SET attempts = ? WHERE event_id = ? AND status = 'pending'",
                (attempts, event_id),
            )
            return False


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[None, None, None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _dump_json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _load_json(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
