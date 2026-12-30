# DevXKit

**0.9.15 is the first public version** of DevXKit, a governed project-operations
CLI by **Jesús Erro**. The canonical repository is
[`jesuserro/devxkit`](https://github.com/jesuserro/devxkit). First-party code,
tests, templates, skills and documentation are licensed under
[Apache-2.0](LICENSE); see [AUTHORS.md](AUTHORS.md) and [NOTICE](NOTICE).

DevXKit provides project adoption diagnostics, deterministic context generation,
database documentation, agent workflow tools, release planning, Playwright
routing, Serena diagnostics, and GitNexus status/recovery helpers. Most commands
inspect or render; review the mutating commands below before applying changes.

DevXKit developed from the private DevX project and its Dotfiles lineage.
This public repository starts from a verified source snapshot, without the
private repository's Git history, issue numbers or audit reports. Earlier
[release notes](releases/README.md) describe private development milestones;
0.9.15 is the public starting point. Existing DevX users should read the
[migration guide](docs/devxkit-migration.md), including the temporary `devx`
executable alias.

## Install

DevXKit is a standard Python package requiring Python 3.11 or newer. For a local
checkout:

```bash
git clone https://github.com/jesuserro/devxkit.git
cd devxkit
uv tool install .
devxkit --version
```

For development, keep the lock authoritative:

```bash
uv sync --locked
uv run --locked devxkit --version
```

Once a release is published, consumers can install the repository tag with
`uv tool install "git+https://github.com/jesuserro/devxkit.git@vX.Y.Z"`. DevXKit
does not require a WorkstationKit or legacy `~/dotfiles` checkout for
installation, `--version`, agent
capabilities, core skills, project adoption, context, release, Playwright,
Serena, or GitNexus behavior.

## Quick start

Add a `.project.toml` to a consumer repository. Start from
[`templates/project/.project.toml`](templates/project/.project.toml), then run:

```bash
devxkit project doctor
devxkit project summary --inventory ~/.config/devxkit/repos.toml
devxkit context build --dry-run
devxkit agent inventory
devxkit agent doctor
devxkit agent capabilities --json
devxkit agent status --diagnose
devxkit knowledge sources
devxkit delivery preflight --github
devxkit delivery status
devxkit delivery gate --pr 43
devxkit skills list
devxkit tools status
devxkit catalog text
devxkit catalog json
devxkit catalog export /tmp/devxkit-catalog.html
devxkit gitnexus status
devxkit serena status
```

## Reusable skill distribution

DevXKit ships its reusable `devxkit-*` skills inside the Python package. Install them
into the standard user-level agent catalog with:

```bash
devxkit skills install --dry-run
devxkit skills install
```

The default target is `~/.agents/skills`; use `--target PATH` when an agent uses
another catalog. Claude Code 2.1.358 did not treat that shared catalog as
sufficient native discovery. After the default install, reconcile its user
catalog from the same packaged source (dry-run first; refuse conflicts):

```bash
devxkit skills install --target ~/.claude/skills --dry-run
devxkit skills install --target ~/.claude/skills
```

Then confirm the nine packaged DXK skills in Claude Code `/skills`. The packaged
`devxkit-director-flow` reference `skill-lifecycle.md` is the procedure source.
For a configuration manager or another explicit destination, use the equivalent
export surface:

```bash
devxkit skills export "$HOME/.config/ai/skills/devxkit" --dry-run
devxkit skills export "$HOME/.config/ai/skills/devxkit"
```

Both commands produce a flat `<target>/<skill-id>/SKILL.md` layout and record
DevXKit-owned content hashes in `<target>/.devxkit-skills-manifest.json`. Repeating the
same command reports `unchanged` without rewriting files. A released DevXKit
upgrade updates unmodified managed skills and removes retired managed skills;
unmanaged collisions or local edits are reported as conflicts and are never
overwritten. `--json` provides the same diagnostics for automation.

Installed skill copies are snapshots: upgrading DevXKit does not change them
until `devxkit skills install` (or `export`) is run again. The packaged skills
are the source; a catalog copy is only what was last installed.

The source is always the installed DevXKit package. WorkstationKit or another workstation
manager may invoke `devxkit skills export` during materialization instead of
carrying a compatibility copy; consumers do not need a runtime path into a
workstation configuration checkout.

The packaged `devxkit-director-flow` skill is the portable Director entry point
(scope, dependency waves, agent assignment, handoff, exact-SHA CI, release, HOLD,
Herdr observation); its `references/` hold checklists and an anonymized case.
The packaged `devxkit-agent-flow` skill covers Director → selected CLI worker →
managed worktree, read-only preflight, concurrent Git writers, test evidence and
later CI/publication gates. Installing or exporting a skill does not prove the
active harness discovered it; verify that separately in the actual harness.
The install/export tests use temporary catalogs and compare the shipped skill
bytes without changing the workstation catalog.

## Agent and AI orientation

- [`AGENTS.md`](AGENTS.md) is the concise agent orientation: project layout,
  safety boundaries, validation gate, documentation index, and legacy boundaries.
- [`CLAUDE.md`](CLAUDE.md) points Claude Code to `AGENTS.md`.
- The packaged `devxkit-director-flow` skill is the Director entry point; the
  packaged `devxkit-agent-flow` skill is the primary runbook for
  Director-scoped implementation work.
- `devxkit agent capabilities --json` lists MCP, CLI, skill and policy capabilities.
- `devxkit catalog export PATH` builds a searchable standalone HTML catalog of
  commands, capabilities, skills and runbooks for humans and AI.

## Intelligence commands

- `devxkit project summary --inventory PATH` — read-only cross-project health
  summary using the explicit repo inventory contract.
- `devxkit agent status --diagnose` — agent process evidence with provenance
  and actionable diagnostics.
- `devxkit knowledge sources` — deterministic scoped discovery of docs, skills
  and context sources, with provenance and staleness (no implicit indexing).
- `devxkit delivery preflight` — redacted Git identity and delivery prerequisites.
  See the [delivery preflight guide](docs/delivery-preflight.md).
- `devxkit delivery status` — exact-HEAD validation and release readiness.
  `--ci` adds GitHub release state, main policy and exact-main sentinel evidence.
- `devxkit delivery gate` — reads classic protection and active rulesets,
  checks the exact PR head and base, and verifies the sentinel at the exact
  merge SHA. Missing or ambiguous evidence yields HOLD. Consumer-declared
  fallback contexts are inferred. See [hosted gates](docs/hosted-gates.md).
- `devxkit task list|plan` — read-only GitHub-backed task inventory, native
  dependency DAG and ready/blocked/unknown states
  ([details](docs/task-engine.md)).
- `devxkit ci plan|run|recover|status` — exact-revision local validation of the committed
  project contract with private evidence; a local PASS is never a hosted check.
  Opt-in `--parallel` runs the committed full validation graph with bounded
  concurrency. Opt-in `--selective --base <sha>` runs only the commands the committed
  impact contract selects, with fail-closed full fallback and `mode`-marked
  evidence. Opt-in exact-step recovery reuses verified steps from an original
  failure at the same SHA. After a metadata-only amend, opt-in
  `--tree-equivalent` can reuse eligible steps from a sealed successful
  full run. Both recovery modes record composite local coverage
  ([details](docs/local-ci.md), [hosted design](docs/hosted-gates.md)).
- `devxkit ci observe` — versioned current, history and performance JSON from
  the private local receipts ([contract](docs/ci-observability.md)).
- `devxkit event poll|run-once|status` — bounded durable event ledger over
  existing native sources (hosted CI runs, task readiness, local CI evidence,
  worker receipts) with deterministic event IDs, private SQLite checkpoints and
  a single recording handler; no daemon and no automatic actions
  ([details](docs/events.md)).
- `devxkit ecosystem status` — read-only typed snapshot over the explicit repo
  inventory: repo/branch/HEAD, declared vs observed tag vs installed version,
  local CI vs hosted checks, ownership and host agent processes, each with
  status and timestamp; offline by default ([details](docs/ecosystem.md)).
- `devxkit dashboard build` — read-only operational HTML dashboard rendered
  from the same typed snapshot: one private, owner-only, self-contained page
  (no server, no external resources, no live monitoring)
  ([details](docs/dashboard.md)).
- `devxkit route plan|claim|handoff|status` — pure route selection from a
  declared per-project policy, installed CLIs and quota evidence (no launch, no
  paid fallback), plus an explicit private worktree reservation with
  process-identity-checked handoff ([details](docs/routing.md)).
- `devxkit workers plan|status|run|evidence` — explicit allowlisted local/SSH
  worker profiles: fixed read-only checkout/health probes over noninteractive
  SSH (BatchMode, strict host keys), and exactly one confirmed execution
  command, the existing exact-revision CI contract; a transport exit is never
  treated as validation PASS ([details](docs/workers.md)).

## Portable verification contracts

- [Playwright portability and WSL/Docker acceptance](docs/playwright-portability.md)
  documents the existing doctor/resolve/run boundary and two-project smoke test.
- [Agent runtime observability](docs/agent-observability.md): read-only
  `devxkit agent status` and `devxkit agent tail codex|claude|opencode`.
- [GitNexus cross-project operations](docs/gitnexus-operations.md): explicit
  repository inventory, `devxkit gitnexus status --all` and explicit
  `devxkit gitnexus refresh --repo NAME | --all` with per-index concurrency.
- [Operational flow](docs/runbooks/operational-flow.md): current multi-agent
  workflow and code-intelligence tool choice (`rg`, GitNexus, Serena,
  ast-grep, Context7).
- [Read-only cross-verification](docs/cross-verification.md) compares exact CI,
  database and deployment identities using existing Director connectors or
  authorized native tools. It is a checklist, not a new integration.

## Herdr cockpit distribution

DevXKit also ships the canonical `jesuserro-cockpit` plugin. Inspect and reconcile
its user-level Herdr registration with:

```bash
devxkit herdr cockpit status
devxkit herdr cockpit link --dry-run
devxkit herdr cockpit link
```

`link` wraps Herdr's supported local-plugin command and reports the resolved
DevXKit source. Repeating it is a no-op when that source is already enabled; a
disabled, stale, or wrong-source registration is relinked and verified. See
[`docs/herdr-cockpit.md`](docs/herdr-cockpit.md) for diagnostics and the
WorkstationKit adoption sequence.

Optional Make aliases are available in
[`mk/devxkit-project.mk`](mk/devxkit-project.mk) and
[`templates/project/Makefile.devxkit.snippet`](templates/project/Makefile.devxkit.snippet).
The authoritative project contract is `.project.toml`; `pyproject.toml` remains
Python packaging configuration.

## Ownership boundary

DevXKit owns reusable product behavior and assets:

- Python CLI source, schemas, embedded agent templates, and release policy;
- the MCP capability-intent manifest used by `devxkit agent capabilities`;
- portable `devxkit-*` workflow skills;
- project adoption templates and documentation;
- frozen DIL R5 compatibility interfaces and reusable exact-HEAD checks;
- the Herdr cockpit plugin source and bridge launchers;
- GitNexus helper runtime used by `devxkit gitnexus`;
- deterministic test fixtures, including WinGet console parser fixtures.

WorkstationKit owns workstation and user configuration:

- the Nix flake, Home Manager modules and sops-nix secret publication
  (Chezmoi and global mise are retired there);
- shell profiles, user-level Codex/Cursor/OpenCode configuration, MCP client
  registrations, and secret locations;
- machine package bootstrap and Windows/WSL workstation setup;
- any legacy `~/.codex/dil.config.toml` overlay, only if retained by the user.
  It is not required for the current workflow.

The `devxkit dotfiles ...` and `devxkit profile ...` command groups retain their
public names as legacy compatibility interfaces. Root discovery uses
`WORKSTATIONKIT_ROOT`, then the `DEVXKIT_DOTFILES_ROOT` / `DEVX_DOTFILES_ROOT`
product bridge and applicable `DOTFILES_ROOT`, `DOTFILES_DIR`, or
`DOTFILES_SOURCE` inputs, then `~/workstationkit`; it never silently falls back
to `~/dotfiles`. WorkstationKit is Nix/Home Manager based and does not contain
the retired `scripts/profile-current.sh`, `bin/dotfiles-update`, Chezmoi, mise,
or old Make backends. Those operations therefore fail closed with migration
guidance unless an explicit legacy checkout supplies the documented backend.
No secret contents are read by standalone commands. See the
[reconciliation audit](docs/workstationkit-reconciliation.md).

See [ownership details](docs/ownership.md) and the
[migration guide](docs/devxkit-migration.md).

## Current operating workflow

ChatGPT is the Director and uses Desktop Commander or authorized CLI/MCP access.
Codex, Claude Code, OpenCode Go and Cursor CLI are interchangeable workers chosen
by task difficulty and available quota. Each task has one authoritative writer
in an isolated worktree. The worker implements, runs native tests and hands
back evidence. The Director reviews, opens or verifies a normal PR, checks
automatic CI on the exact revision, integrates and completes the final gate.
DevXKit is a toolbox, not a mandatory orchestrator. No issue-comment callback,
Delivery Pack, Herdr bridge or DIL slice is needed for ordinary work.

- [Operational runbook](docs/runbooks/operational-flow.md)
- [Final gate runbook](docs/runbooks/final-gate.md)
- [Frozen historical DIL contracts](docs/legacy-dil.md) — compatibility only.

## Mutating commands

Most commands inspect or render. Bounded mutators require explicit flags:

- `devxkit release create --yes` can publish an already-reviewed release only
  from clean, synchronized `main`; agents must not pass `--yes` autonomously.
  The plan verifies the tag's tagger against the authenticated GitHub account
  and never prints an address. `--tagger-noreply` signs the tag with the
  account's noreply address for that command only, and
  `--recover-rejected-tag OBJECT` authorizes replacing one inspected unpublished
  local tag object that GitHub rejected (GH007); see [release identity](docs/release-identity.md).
- `devxkit agent slice start` changes Git state by creating/checking out the
  prepared feature branch.
- `devxkit agent validate` is a compatibility gate for explicitly prepared slices.
  Ordinary work uses the repository’s native validation commands directly.
- `devxkit gitnexus refresh --repo NAME | --all` analyzes only drifted, free,
  clean indexes from the explicit inventory; `--dry-run` reports decisions.
- `devxkit agent ops pr-create` and `delivery-publish` use GitHub only when invoked
  without dry-run/local-only guards.
- legacy dotfiles compatibility mutators retain their explicit confirmation
  requirements, validate the WorkstationKit canonical remote where applicable,
  and refuse the current WorkstationKit layout before invoking retired backends.

## Development and validation

See [standalone validation](docs/validation.md) for the disposable wheel smoke
procedure and the limits of local evidence.

```bash
uv lock --check
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pytest
```

Normal unit tests require no PostgreSQL, Docker, Herdr, GitNexus, Playwright,
GitHub access, or workstation configuration checkout. PostgreSQL integration tests skip unless
`DEVXKIT_TEST_DATABASE_URL` is set. Playwright E2E tests skip unless
`DEVXKIT_PLAYWRIGHT_E2E=1` is set.

GitHub Actions runs the locked lock/format/lint/type/full-pytest gate and the
installed wheel smoke on pull requests. Pushes to `main` run a lightweight
sentinel against the exact pushed SHA: lock/version and current CI, catalog,
toolchain and capability contracts. The historical DIL comment callback was
removed in v0.9.14: comments do not trigger CI. CI pins uv 0.14.0; the compatible
project range (`>=0.13.7,<0.15.0`) still admits Dependabot's uv 0.13.7 and uv 0.13.13.

## Compatibility notes

- Project-local skills live in `.agents/skills/` and override packaged DevXKit
  skills by ID. Additional roots may be declared in `[devxkit.skills].paths`.
- `.agents/context/` is generated and should be ignored; do not ignore the
  whole `.agents/` directory.
- Machine-readable commands emit one JSON document on stdout.
- Historical DevX commands in earlier release notes describe private milestones;
  use `devxkit` and the current migration guide for new integrations.
- `.serena/project.yml` is the versioned Python workspace configuration;
  `.serena/project.local.yml` remains ignored for machine-specific overrides.
