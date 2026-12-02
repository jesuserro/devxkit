"""Committed selective-validation contract and changed-path impact decisions.

Selective runs are **opt-in** (``devxkit ci run --selective --base <sha>``) and
only ever execute a subset chosen by the *committed* project contract
(``[[devxkit.agent.validation.selective.impact]]`` rules in ``.project.toml``).
The tool itself never invents a subset. Every decision is conservative and
fail-closed: an unreadable diff, an oversized diff, an empty diff, any
config/dependency/workflow change, any changed path no rule matches, or a
selection that would cover every command falls back to the **full** gate, and
the fallback reasons are recorded in the evidence. A selective PASS is
therefore always distinguishable from a full-gate PASS and never weakens the
hosted checks: nothing here touches GitHub, required checks or workflows.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from devxkit.ci.runner import CiRefusal, _git
from devxkit.compat import product_config

MAX_RULES = 16
MAX_PATTERNS_PER_RULE = 32
MAX_PATTERN_CHARS = 128
MAX_CHANGED_PATHS = 512
MAX_REASON_CHARS = 200
MAX_REASON_PATHS = 3
# Any change to these paths always runs the full gate: the validation contract
# itself, Python packaging/dependency metadata, and hosted workflow/config.
FORCED_FULL_PATTERNS = (".project.toml", "pyproject.toml", "uv.lock", ".github/**")

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# Segment characters allowed in patterns: plain names plus glob syntax. No
# backslashes, control characters, quotes or leading "/" can appear, so a
# pattern can never smuggle anything into git or a shell.
_PATTERN_RE = re.compile(r"^[A-Za-z0-9._*?\[\]/-]+$")
_SELECTIVE_KEYS = {"impact"}
_IMPACT_KEYS = {"name", "paths", "run"}


class SelectiveContractError(ValueError):
    """The committed selective contract is malformed; nothing selective ran."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True, slots=True)
class ImpactRule:
    """One committed impact class: matching paths and the commands it runs."""

    name: str
    paths: tuple[str, ...]
    run: tuple[int, ...]  # 1-based indices into the committed commands


@dataclass(frozen=True, slots=True)
class SelectiveContract:
    rules: tuple[ImpactRule, ...]


@dataclass(frozen=True, slots=True)
class SelectionDecision:
    """The recorded outcome of one selective request; always truthful."""

    mode: str  # "selective" | "full" (full = fail-closed fallback)
    decision: str  # "selective" | "full_fallback"
    base: str
    changed_paths_count: int
    matched_rules: tuple[str, ...]
    selected: tuple[int, ...]  # ascending 1-based indices (selective only)
    skipped: tuple[int, ...]
    reasons: tuple[str, ...]

    def as_json(self) -> dict[str, object]:
        return {
            "requested": True,
            "mode": self.mode,
            "decision": self.decision,
            "base": self.base,
            "changed_paths_count": self.changed_paths_count,
            "matched_rules": list(self.matched_rules),
            "selected_commands": list(self.selected),
            "skipped_commands": list(self.skipped),
            "reasons": list(self.reasons),
        }


def match_path(path: str, pattern: str) -> bool:
    """Match one repo-relative path against one pattern.

    ``*``/``?``/``[...]`` never cross a ``/``; ``**`` crosses any number of
    segments, except a *trailing* ``**`` requires at least one segment (so
    ``docs/**`` matches everything under ``docs/`` but not a root file named
    ``docs``). Matching is exact-case and conservative.
    """
    return _match_segments(path.split("/"), pattern.split("/"))


def _match_segments(segments: list[str], patterns: list[str]) -> bool:
    if not patterns:
        return not segments
    head = patterns[0]
    if head == "**":
        if len(patterns) == 1:
            return bool(segments)
        return any(
            _match_segments(segments[offset:], patterns[1:]) for offset in range(len(segments) + 1)
        )
    if not segments or not fnmatchcase(segments[0], head):
        return False
    return _match_segments(segments[1:], patterns[1:])


def _clip(text: str) -> str:
    return text[:MAX_REASON_CHARS]


def _matches_any(path: str, patterns: tuple[str, ...]) -> bool:
    return any(match_path(path, pattern) for pattern in patterns)


def _rule(raw: object, index: int, command_count: int) -> ImpactRule:
    where = f"selective.impact[{index}]"
    if not isinstance(raw, dict):
        raise SelectiveContractError([f"{where} must be a table"])
    unknown = sorted(set(raw) - _IMPACT_KEYS)
    if unknown:
        raise SelectiveContractError([f"{where} has unknown keys: {', '.join(unknown)}"])
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise SelectiveContractError([f"{where}.name must be a bounded lower-case identifier"])
    raw_paths = raw.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise SelectiveContractError([f"{where}.paths must be a nonempty list of patterns"])
    if len(raw_paths) > MAX_PATTERNS_PER_RULE:
        raise SelectiveContractError([f"{where}.paths exceeds {MAX_PATTERNS_PER_RULE} patterns"])
    paths: list[str] = []
    for pattern in raw_paths:
        if (
            not isinstance(pattern, str)
            or not pattern
            or len(pattern) > MAX_PATTERN_CHARS
            or pattern.startswith("/")
            or not _PATTERN_RE.fullmatch(pattern)
        ):
            raise SelectiveContractError(
                [f"{where}.paths has an invalid pattern: expected a bounded repo-relative glob"]
            )
        paths.append(pattern)
    raw_run = raw.get("run")
    if not isinstance(raw_run, list) or not raw_run:
        raise SelectiveContractError(
            [f"{where}.run must be a nonempty list of 1-based command indices"]
        )
    run: list[int] = []
    for value in raw_run:
        # bool is an int subclass and must never pass as an index.
        if type(value) is not int or not 1 <= value <= command_count:
            raise SelectiveContractError(
                [f"{where}.run indices must be integers 1..{command_count}"]
            )
        run.append(value)
    if len(set(run)) != len(run):
        raise SelectiveContractError([f"{where}.run indices must be unique"])
    return ImpactRule(name=name, paths=tuple(paths), run=tuple(sorted(run)))


def load_selective_contract(root: Path, command_count: int) -> SelectiveContract | None:
    """Parse the committed selective contract; ``None`` when none is declared.

    Only the ``[devxkit.agent.validation.selective]`` table is strict here:
    a malformed selective contract never breaks a plain full run, because this
    parser is consulted only when ``--selective`` is explicitly requested.
    """
    config = root / ".project.toml"
    try:
        payload = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SelectiveContractError([f"config_unreadable: {type(error).__name__}"]) from None
    table = product_config(payload)
    agent = table.get("agent") if isinstance(table, dict) else None
    validation = agent.get("validation") if isinstance(agent, dict) else None
    selective = validation.get("selective") if isinstance(validation, dict) else None
    if selective is None:
        return None
    if not isinstance(selective, dict):
        raise SelectiveContractError(["selective must be a table"])
    unknown = sorted(set(selective) - _SELECTIVE_KEYS)
    if unknown:
        raise SelectiveContractError([f"selective has unknown keys: {', '.join(unknown)}"])
    raw_rules = selective.get("impact")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise SelectiveContractError(["selective.impact must declare at least one impact rule"])
    if len(raw_rules) > MAX_RULES:
        raise SelectiveContractError([f"selective.impact exceeds {MAX_RULES} rules"])
    rules = tuple(_rule(raw, index, command_count) for index, raw in enumerate(raw_rules))
    names = [rule.name for rule in rules]
    if len(set(names)) != len(names):
        raise SelectiveContractError(["selective.impact has a duplicate rule name"])
    return SelectiveContract(rules=rules)


def _full(
    base: str,
    reasons: list[str],
    *,
    matched: tuple[str, ...] = (),
    changed: int = 0,
) -> SelectionDecision:
    return SelectionDecision(
        mode="full",
        decision="full_fallback",
        base=base,
        changed_paths_count=changed,
        matched_rules=matched,
        selected=(),
        skipped=(),
        reasons=tuple(reasons),
    )


def compute_decision(
    root: Path,
    *,
    base: str,
    head: str,
    command_count: int,
    contract: SelectiveContract,
) -> SelectionDecision:
    """Decide one selective request. Full fallback is the fail-closed default."""
    try:
        out = _git(root, "diff", "--name-only", "-z", "--no-renames", base, head)
    except (CiRefusal, UnicodeDecodeError):
        # An unreadable diff is ambiguity, and ambiguity always means the
        # full gate — never a silently partial selection.
        return _full(base, ["changed_paths_unreadable: git diff failed"])
    paths = [path for path in out.split("\0") if path]
    if not paths:
        return _full(base, ["no_changes: the base..head diff is empty"])
    if len(paths) > MAX_CHANGED_PATHS:
        return _full(
            base,
            [f"changed_paths_exceed_bound: {len(paths)} changed paths exceed {MAX_CHANGED_PATHS}"],
            changed=len(paths),
        )
    forced = [path for path in paths if _matches_any(path, FORCED_FULL_PATTERNS)]
    if forced:
        sample = ", ".join(forced[:MAX_REASON_PATHS])
        return _full(
            base,
            ["forced_full_path: config/dependency/workflow change (" + _clip(sample) + ")"],
            changed=len(paths),
        )
    matched: list[str] = []
    selected: set[int] = set()
    for rule in contract.rules:
        if any(_matches_any(path, rule.paths) for path in paths):
            matched.append(rule.name)
            selected.update(rule.run)
    unmatched = next(
        (
            path
            for path in paths
            if not any(_matches_any(path, rule.paths) for rule in contract.rules)
        ),
        None,
    )
    if unmatched is not None:
        return _full(
            base,
            [f"unmatched_path: no committed impact rule matches {_clip(unmatched)}"],
            matched=tuple(matched),
            changed=len(paths),
        )
    if not selected:
        return _full(
            base,
            ["no_commands_selected: matched rules selected no commands"],
            matched=tuple(matched),
            changed=len(paths),
        )
    if len(selected) == command_count:
        return _full(
            base,
            ["selection_equals_full: every command is selected"],
            matched=tuple(matched),
            changed=len(paths),
        )
    return SelectionDecision(
        mode="selective",
        decision="selective",
        base=base,
        changed_paths_count=len(paths),
        matched_rules=tuple(matched),
        selected=tuple(sorted(selected)),
        skipped=tuple(index for index in range(1, command_count + 1) if index not in selected),
        reasons=(),
    )
