# GitHub task inventory (`devxkit task`)

Read-only task inventory and dependency planning. **GitHub is the only
authority**: issues, milestones, native issue dependencies and pull requests are
read live on every call. DevXKit keeps no cache, database, daemon or second
task list, and issues no GitHub write (every request is `gh api --method GET`).

## Commands

| Command | Effect |
|---------|--------|
| `devxkit task list [--repo OWNER/REPO]... [--state open\|closed\|all] [--milestone N\|TITLE] [--prs] [--pr-checks N] [--json]` | Tasks with `ready` / `blocked` / `unknown` / `closed` readiness. |
| `devxkit task plan` (same options) | Dependency waves over open tasks; wave 0 is ready now. |

Exit codes: `0` complete, `1` the GitHub read failed (no partial inventory is
claimed), `2` usage, `3` incomplete: a cycle, an unreadable or unknown
dependency, or truncation. JSON is still printed for exit 3.

## Identity

`--repo` is repeatable (max 5) and explicit. Without it the checkout's GitHub
`origin` remote is used and reported as `repo_source: "git-origin"`. Tasks and
dependencies use stable lower-case `owner/repo#number` refs. Cross-repo edges
come only from the `repository_url` GitHub reports on the dependency; a missing
or malformed target is `unknown`, never guessed from text or titles.

## Data sources and bounds

- Issues: `GET /repos/{repo}/issues` via `gh api --paginate --slurp`; pull
  requests in that listing are counted and skipped.
- Dependencies: `GET /repos/{repo}/issues/{n}/dependencies/blocked_by`, only for
  open issues whose `issue_dependencies_summary.total_blocked_by` is non-zero,
  at most `--max-dependency-calls` (default 100). Beyond the budget a task is
  `unknown` (fail closed).
- PRs (`--prs`): `GET /repos/{repo}/pulls?state=open`. Checks
  (`--pr-checks N`): `GET /commits/{head_sha}/check-runs` for at most N heads.
  Each result carries the exact `head_sha`; `success` only when every run
  completed green. PRs without a check query report `not_queried`, never success.
  PRs are not linked to issues by guessing from branch names or text.
- Per-request `--timeout` (default 30s, max 120s) and `--max-issues` (default
  500, max 2000; excess marks the inventory incomplete).
- Titles, state, milestone, label names and timestamps are output. Issue and PR
  bodies are discarded at parse time and never printed. Credentials are never
  read; `gh` resolves its own authentication.

## Readiness rules

A closed dependency is satisfied. An open dependency makes the task `blocked`.
A dependency with unknown state, an unreadable dependency list, or membership in
a cycle makes the task `unknown` (unless a definite open dependency already
blocks it). Only a task whose dependencies are all closed is `ready`. Cycles are
reported in `cycles` and `problems`, and their members are `unschedulable`.

## JSON (`schema_version: 1`)

`kind` is `task_list` or `task_plan`. Common fields: `read_only`, `authority`,
`fetched_at`, `complete`, `problems`, `sources[]` (per-repo counts and API call
counts), `counts`, `tasks[]`, `pull_requests` (`null` unless requested). `plan`
adds `waves[]`, `unschedulable[]` and `cycles[]`. Each task has `ref`, `title`,
`url`, `state`, `readiness`, `milestone`, `labels`, `blocked_by` (`null` when
unreadable) and `reasons`.

## Limits

No writes (labels, comments, status, dependency edits) are implemented; that is
left to explicitly authorized later work. Readiness is a planning signal, not
permission to start work: the Director still decides and reviews exact-head CI.
