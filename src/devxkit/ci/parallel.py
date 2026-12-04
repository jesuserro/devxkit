"""Explicit validation graph and single-process local scheduler."""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from threading import current_thread, main_thread
from time import monotonic, monotonic_ns, sleep
from typing import TYPE_CHECKING

from . import runner, telemetry

if TYPE_CHECKING:
    from collections.abc import Generator

NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
POLL_SECONDS = 0.01
DRIFT_SECONDS = 0.25
PUBLISH_SECONDS = 0.1


@dataclass(frozen=True)
class Node:
    id: str
    index: int
    needs: tuple[str, ...]
    group: str
    resources: tuple[str, ...]


@dataclass(frozen=True)
class Graph:
    max_parallel: int
    groups: dict[str, int]
    resources: dict[str, int]
    steps: tuple[Node, ...]
    topological: tuple[str, ...]

    def evidence(self) -> dict:
        return {
            "max_parallel": self.max_parallel,
            "groups": self.groups,
            "resources": self.resources,
            "steps": [asdict(node) for node in self.steps],
        }


def _capacity(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 1000:
        raise ValueError("capacities must be integers between 1 and 1000")
    return value


def _name(value: object) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("IDs must match [a-z][a-z0-9_-]{0,63}")
    return value


def _capacities(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        raise ValueError("groups and resources must be tables")
    return {_name(key): _capacity(capacity) for key, capacity in value.items()}


def _references(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("needs and resources must be explicit arrays")
    references = tuple(_name(item) for item in value)
    if len(references) != len(set(references)):
        raise ValueError("duplicate reference")
    return references


def load(document: dict, commands: tuple[str, ...]) -> Graph | None:
    table = document
    for key in ("devxkit", "agent", "validation"):
        table = table.get(key)
        if not isinstance(table, dict):
            return None
    if "parallel" not in table:
        return None
    declared = table.get("commands")
    if (
        not isinstance(declared, list)
        or any(not isinstance(command, str) or not command.strip() for command in declared)
        or tuple(command.strip() for command in declared) != commands
    ):
        raise ValueError("parallel commands must be an unambiguous list of non-empty strings")
    return parse(table["parallel"], len(commands))


def parse(raw: object, command_count: int) -> Graph:
    if not isinstance(raw, dict) or set(raw) != {"max_parallel", "groups", "resources", "steps"}:
        raise ValueError("parallel requires max_parallel, groups, resources and steps")
    limit = _capacity(raw["max_parallel"])
    groups, resources = _capacities(raw["groups"]), _capacities(raw["resources"])
    steps = raw["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) == command_count <= 1000:
        raise ValueError("parallel must cover all validation commands")
    nodes = []
    for index, step in enumerate(steps, 1):
        if (
            not isinstance(step, dict)
            or set(step) != {"id", "index", "needs", "group", "resources"}
            or type(step["index"]) is not int
            or step["index"] != index
        ):
            raise ValueError("parallel steps must explicitly cover command indices in order")
        node = Node(
            _name(step["id"]),
            index,
            _references(step["needs"]),
            _name(step["group"]),
            _references(step["resources"]),
        )
        if node.group not in groups or not resources.keys() >= set(node.resources):
            raise ValueError(f"{node.id}: unknown group or resource")
        nodes.append(node)
    edges = {node.id: node.needs for node in nodes}
    if len(edges) != len(nodes) or any(set(needs) - edges.keys() for needs in edges.values()):
        raise ValueError("duplicate step ID or unknown dependency")
    try:
        topological = tuple(TopologicalSorter(edges).static_order())
    except CycleError as error:
        raise ValueError("parallel dependency cycle") from error
    return Graph(limit, groups, resources, tuple(nodes), topological)


@dataclass
class Active:
    process: subprocess.Popen
    started: float


@dataclass
class Wait:
    since: float
    reason: str = "dependency"
    dependency: float = 0.0
    resource: float = 0.0
    slot: float = 0.0

    def change(self, reason: str, now: float) -> None:
        if reason == self.reason:
            return
        setattr(self, self.reason, getattr(self, self.reason) + max(0.0, now - self.since))
        self.reason, self.since = reason, now

    def evidence(self, now: float) -> dict:
        return {
            f"{kind}_wait_seconds": round(
                getattr(self, kind) + (max(0.0, now - self.since) if kind == self.reason else 0),
                6,
            )
            for kind in ("dependency", "resource", "slot")
        }


@dataclass
class Cancellation:
    requested: bool = False

    def request(self, *_: object) -> None:
        self.requested = True


@contextlib.contextmanager
def cancellation() -> Generator[Cancellation]:
    if sys.platform != "linux" or not Path("/proc/self/stat").is_file():
        raise runner.CiRefusal(["parallel CI requires Linux process-group verification"])
    if current_thread() is not main_thread() or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise runner.CiRefusal(["parallel CI requires main-thread ownership of child reaping"])
    token = Cancellation()
    with contextlib.ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, token.request)
            stack.callback(signal.signal, sig, previous)
        yield token


def _launch(step: runner.PlannedStep, root: Path, log: Path, env: dict[str, str]) -> Active:
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        started = monotonic()
        return Active(runner._spawn_step(step, root, env, fd), started)
    finally:
        os.close(fd)


def _group_exists(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _leader_exited(job: Active) -> bool:
    if job.process.returncode is not None:
        return True
    # Retain the exited leader until the group can be verified. Its unreaped
    # PID anchors the group ID during signals, even if a descendant exits.
    return os.waitid(os.P_PID, job.process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _group_has_followers(pid: int) -> bool:
    for path in Path("/proc").iterdir():
        if not path.name.isascii() or not path.name.isdecimal() or path.name == str(pid):
            continue
        try:
            # comm can contain spaces and parentheses. The next fields are
            # state, parent PID, process group, and session.
            fields = (path / "stat").read_bytes().rsplit(b")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if fields[2] == str(pid).encode():
            return True
    return False


def _drained(job: Active) -> bool:
    if not _leader_exited(job):
        return False
    pid = job.process.pid
    if job.process.returncode is None:
        if _group_has_followers(pid):
            return False
        job.process.wait()
    return not _group_exists(pid)


def _cleanup(active: dict[str, Active]) -> dict[str, float]:
    """Return observation times for groups confirmed absent with leaders reaped."""
    pending = dict(active)
    drained = {}
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for job in pending.values():
            if job.process.returncode is None:
                with contextlib.suppress(OSError):
                    _leader_exited(job)
                    os.killpg(job.process.pid, sig)
        deadline = monotonic() + runner.KILL_GRACE_SECONDS
        while pending:
            for name, job in list(pending.items()):
                try:
                    if _drained(job):
                        drained[name] = monotonic()
                        del pending[name]
                except OSError:
                    continue
            if not pending or monotonic() >= deadline:
                break
            sleep(POLL_SECONDS)
    for job in pending.values():
        # Reap a leader that died even if a follower could not be verified.
        with contextlib.suppress(OSError):
            job.process.poll()
    return drained


class Coordinator:
    def __init__(
        self, report: runner.RunReport, graph: Graph, env: dict[str, str], started: float
    ) -> None:
        self.report = report
        self.graph = graph
        self.env = env
        self.active: dict[str, Active] = {}
        self.finished: set[str] = set()
        self.pending = {node.id: node for node in graph.steps}
        self.waits = {
            node.id: Wait(started, "dependency" if node.needs else "slot") for node in graph.steps
        }
        self.groups: Counter[str] = Counter()
        self.resources: Counter[str] = Counter()
        self.result_path = report.evidence_dir / "result.json"

    def _entry(self, node: Node) -> runner.StepResult:
        return self.report.steps[node.index - 1]

    def _log(self, node: Node) -> Path:
        return self.report.evidence_dir / f"step-{node.index:02d}.log"

    def _publish(self) -> None:
        runner.atomic_write_json(self.result_path, self.report.as_json())

    def _finish(self, node: Node, status: str, reason: str | None, now: float | None) -> None:
        entry = self._entry(node)
        job = self.active[node.id]
        entry.status, entry.reason = status, reason
        entry.exit_code = job.process.returncode
        entry.duration_seconds = round(now - job.started, 6) if now is not None else None
        assert entry.observation is not None
        entry.observation["finished_at"] = telemetry.utc_now()
        entry.observation["finished_ns"] = int(now * 1e9) if now is not None else None
        if now is not None:
            entry.log = {"file": self._log(node).name}

    def _collect(self) -> tuple[str, str, str | None] | None:
        outcome = None
        completed = False
        for node in self.graph.steps:
            job = self.active.get(node.id)
            if job is None:
                continue
            if monotonic() - job.started >= self.report.timeout_seconds:
                outcome = outcome or (
                    "timeout",
                    f"exceeded {self.report.timeout_seconds:g}s step timeout",
                    node.id,
                )
            elif _leader_exited(job):
                if not _drained(job):
                    outcome = outcome or (
                        "fail",
                        "process group remained active after leader exit",
                        node.id,
                    )
                    continue
                code = job.process.returncode
                self._finish(node, "pass" if code == 0 else "fail", None, monotonic())
                del self.active[node.id]
                self.groups[node.group] -= 1
                self.resources.subtract(node.resources)
                completed = True
                if code == 0:
                    self.finished.add(node.id)
                else:
                    outcome = outcome or ("fail", f"command exited {code}", node.id)
        if completed:
            self._publish()
        return outcome

    def _wait_reason(self, node: Node) -> str | None:
        if not self.finished.issuperset(node.needs):
            return "dependency"
        if any(self.resources[name] >= self.graph.resources[name] for name in node.resources):
            return "resource"
        if (
            len(self.active) >= self.graph.max_parallel
            or self.groups[node.group] >= self.graph.groups[node.group]
        ):
            return "slot"
        return None

    def _admit(self, token: Cancellation) -> tuple[str, str, str | None] | None:
        for name, node in list(self.pending.items()):
            if token.requested:
                return "cancelled", "signal received", None
            wait = self.waits[name]
            now = monotonic()
            reason = self._wait_reason(node)
            entry = self._entry(node)
            if reason:
                wait.change(reason, now)
                assert entry.observation is not None
                entry.observation.update(wait.evidence(now), wait_reason=reason)
                continue
            entry.observation = {
                **wait.evidence(monotonic()),
                "started_at": telemetry.utc_now(),
                "started_ns": monotonic_ns(),
                "phase": "launching",
                "child": None,
            }
            entry.status = "running"
            del self.pending[name]
            self._publish()
            if token.requested:
                entry.status = "not_run"
                return "cancelled", "signal received", None
            if drift := runner.checked_drift(self.report.workspace):
                entry.status, entry.reason = "not_run", drift
                return "drift", drift, None
            if outcome := self._collect():
                entry.status, entry.reason = "not_run", outcome[1]
                return outcome
            if token.requested:
                entry.status = "not_run"
                return "cancelled", "signal received", None
            try:
                job = _launch(
                    self.report.workspace.steps[node.index - 1],
                    self.report.workspace.root,
                    self._log(node),
                    self.env,
                )
            except (OSError, ValueError):
                entry.status, entry.reason = "fail", "unable to launch command"
                return "fail", entry.reason, name
            self.active[name] = job
            self.groups[node.group] += 1
            self.resources.update(node.resources)
            entry.observation.update(
                child=telemetry.process_identity(job.process.pid),
                process_group=job.process.pid,
                phase="launched",
                started_ns=int(job.started * 1e9),
            )
            self._publish()
        return None

    def run(self, token: Cancellation) -> bool:
        """Return whether owned group cleanup was verified."""
        assert self.report.observation is not None
        self.report.observation.update(execution="parallel", graph=self.graph.evidence())
        for entry in self.report.steps:
            entry.observation = {}
        next_drift = next_publish = 0.0
        outcome = None
        try:
            while self.pending or self.active:
                now = monotonic()
                if token.requested:
                    outcome = "cancelled", "signal received", None
                    break
                if now >= next_drift:
                    next_drift = now + DRIFT_SECONDS
                    if drift := runner.checked_drift(self.report.workspace):
                        outcome = "drift", drift, None
                        break
                outcome = self._collect() or self._admit(token)
                if outcome:
                    break
                if self.pending and now >= next_publish:
                    self._publish()
                    next_publish = now + PUBLISH_SECONDS
                if self.active:
                    sleep(POLL_SECONDS)
        finally:
            stopped = monotonic()
            try:
                if outcome and self.active:
                    for node in self.graph.steps:
                        if node.id not in self.active:
                            continue
                        observation = self._entry(node).observation
                        assert observation is not None
                        observation["phase"] = "stopping"
                    self._publish()
            finally:
                drained = _cleanup(self.active)
        cleaned = len(drained) == len(self.active)
        if outcome:
            status, reason, culprit = outcome
            self.report.result = status
            for node in self.graph.steps:
                if node.id in self.active:
                    terminal = status if node.id == culprit or status == "drift" else "cancelled"
                    detail = reason if terminal == status else f"stopped after {culprit}: {reason}"
                    self._finish(node, terminal, detail, drained.get(node.id))
                elif node.id in self.pending:
                    entry = self._entry(node)
                    entry.reason = reason
                    entry.observation = self.waits[node.id].evidence(stopped)
        elif token.requested:
            self.report.result = "cancelled"
        for node in self.graph.steps:
            entry = self._entry(node)
            if entry.log is not None:
                entry.log = runner._log_summary(self._log(node))
        elapsed = [
            entry.duration_seconds
            for entry in self.report.steps
            if (entry.observation or {}).get("phase") in ("launched", "stopping")
        ]
        self.report.observation["executed_step_seconds"] = (
            round(sum(seconds for seconds in elapsed if seconds is not None), 6)
            if None not in elapsed
            else None
        )
        self.report.observation["cleanup"] = "verified" if cleaned else "unknown"
        if not cleaned:
            self.report.result = "fail"
        return cleaned

    def dag_seconds(self) -> float:
        by_id = {node.id: node for node in self.graph.steps}
        paths: dict[str, float] = {}
        for name in self.graph.topological:
            node = by_id[name]
            duration = self._entry(node).duration_seconds
            assert duration is not None
            paths[name] = duration + max((paths[parent] for parent in node.needs), default=0.0)
        return round(max(paths.values()), 6)
