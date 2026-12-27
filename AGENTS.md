# DevXKit Agent Orientation

DevXKit is a governed project-operations CLI by Jesús Erro, licensed under
Apache-2.0. Its canonical repository is `jesuserro/devxkit`; 0.9.15 is the
first public version. This launch tree starts a new public Git history from
a verified source snapshot. Earlier release notes describe private milestones.
The authoritative project contract is `.project.toml`; Python packaging metadata
lives in `pyproject.toml`.

## Quick reference

| Need | Command |
|------|---------|
| Version | `devxkit --version` |
| Project health | `devxkit project doctor` |
| Cross-project summary | `devxkit project summary --inventory PATH` |
| Agent workflow readiness | `devxkit agent doctor` |
| Agent status/provenance | `devxkit agent status --diagnose` |
| Workspace identity | `devxkit agent preflight --local-only --json` |
| Capability catalog | `devxkit agent capabilities --json` |
| Knowledge sources | `devxkit knowledge sources` |
| Delivery readiness | `devxkit delivery status` |
| Hosted-gate evidence | `devxkit delivery gate --pr N` |
| Exact-head local gate | `devxkit ci plan` / `devxkit ci run --expected-head SHA` |
| GitHub task inventory/plan | `devxkit task list` / `devxkit task plan` |
| Event ledger | `devxkit event poll` / `run-once` / `status` |
| Route plan / ownership | `devxkit route plan` / `claim` / `handoff` / `status` |
| Distributed workers | `devxkit workers plan` / `status` / `run` / `evidence` |
| Ecosystem snapshot | `devxkit ecosystem status --json` |
| Operational dashboard | `devxkit dashboard build` |
| Skill catalog | `devxkit skills list` |
| Director procedure | `devxkit skills show devxkit-director-flow` |
| Human/AI HTML catalog | `devxkit catalog export PATH` |
| Routine PR validation | Focused native checks, then required GitHub checks |

## Current operating model

ChatGPT Director → Desktop Commander / authorized CLI → selected implementer
(Codex, Claude Code, OpenCode Go or Cursor CLI) → isolated worktree → native
validation → ordinary PR → automatic CI → merge → final gate.

- The Director chooses and relieves agents according to difficulty and available
  quota. One authoritative writer per worktree; do not modify other tasks.
- The public default is portable direct work. For a personal Herdr-first opt-in,
  launch every implementer in a dedicated Capacity task tab through DevXKit
  1.19's `devxkit herdr native-launch`. Verify the visible central terminal
  and genuine native Agents status separately before edits. Missing evidence
  is HOLD. A headless fallback requires explicit operator approval.
- In that personal setup, HOME DC WSL runs Linux project commands, including
  native-launch from the registered WSL Core environment. HOME DC Windows
  handles native host checks and recovery. These are separate connectors.
  WorkstationKit owns provisioning and private recovery.
- DIL is frozen historical compatibility, not the current workflow. No callback
  marker, Delivery Pack, Herdr bridge or PKC is required for ordinary work.
- Never open Cursor IDE or start another agent/bridge implicitly. No paid
  fallback or inferred quota. Report exact evidence and limitations.
- Follow the task's authorization for commits and publication. The Director
  reviews exact-head CI before integration and completes the final gate.
- Inspect command help and effects; read-only diagnostics must not mutate
  configuration or refresh indexes implicitly.
- Discover installed code-intelligence tools; call them only when the task
  needs them. See `docs/runbooks/operational-flow.md`.

Directors: load the packaged `devxkit-director-flow` skill (workers use
`devxkit-agent-flow`). See `docs/runbooks/operational-flow.md` and `docs/runbooks/final-gate.md`.

## Where things live

- CLI source: `src/devxkit/`
- Packaged skills/runbooks: `src/devxkit/assets/skills/devxkit/`
- MCP capability manifest: `src/devxkit/assets/mcps/MANIFEST.yaml`
- Schemas: `src/devxkit/*/schemas/`
- Tests: `tests/`
- Documentation: `docs/`
- CI: `.github/workflows/`

## Validation gate

For routine public DevXKit PRs, run fast, focused native checks relevant to
the change before handoff. Complete any local-only validation obligations
that apply to the change. GitHub Actions runs exhaustive PR validation
and wheel smoke. Verify required hosted checks against the exact PR head
and base, then verify the sentinel at the exact merge commit.

The exhaustive local gate is available when explicitly requested or when
a specific local obligation requires it:

```bash
uv lock --check
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pytest
```

See [standalone validation](docs/validation.md) for the exact-head local runner
and wheel smoke. The prepared-slice interface
`devxkit agent validate <issue-number>` retains its configured gate.

## Documentation index

- `README.md` — install, quick start, reusable skills, ownership boundary.
- `docs/runbooks/operational-flow.md` — current multi-agent flow and
  code-intelligence tool choice.
- `docs/runbooks/final-gate.md` — CI, integration, release and cleanup.
- `docs/release-identity.md` — release tagger identity preflight, authorization and GH007 recovery.
- `docs/legacy-dil.md` — frozen historical reference only.
- `docs/project-adoption.md` — `.project.toml` and adoption diagnostics.
- `docs/agent-observability.md` — `devxkit agent status` / `tail` contracts.
- `docs/gitnexus-operations.md` — explicit inventory and refresh semantics.
- `docs/herdr-cockpit-discovery.md` — v1.1 Herdr evidence, decision and `cockpit panes`.
- `docs/herdr-native-observation.md` — native App observe/launch and OSC 7501 boundary.
- `docs/runbooks/native-agent-visibility-host-handoff.md` — host hook handoff for App status.
- `docs/ownership.md` — DevXKit vs WorkstationKit ownership.
- `docs/workstationkit-reconciliation.md` — active, compatibility, generic, and historical references.
- `docs/cutover-manifest.md` — compatibility/cutover notes.
- `docs/cross-verification.md` — read-only cross-verification checklist.
- `docs/validation.md` — canonical local gate and clean-HOME wheel smoke.
- `docs/task-engine.md` — read-only GitHub task inventory and dependency planning.
- `docs/events.md` — bounded durable event ledger: sources, identity, handler, limits.
- `docs/ecosystem.md` — read-only cross-project snapshot: sources, statuses, opt-ins, privacy.
- `docs/dashboard.md` — read-only operational HTML dashboard over the ecosystem snapshot.
- `docs/routing.md` — evidence-driven route plan, explicit worktree claim/handoff, limits.
- `docs/workers.md` — explicit allowlisted local/SSH worker profiles, fixed read-only probes and the one confirmed exact-revision CI command.
- `docs/local-ci.md` — `devxkit ci` exact-revision local runner, evidence, opt-in selective validation and limits.
- `docs/hosted-gates.md` — reusable exhaustive-PR/main-sentinel hosted design and its trust boundaries.
- `releases/README.md` — public release and private milestone distinction.
- `docs/devxkit-migration.md` — configuration bridges and consumer cutover guidance.

See [CI observability](docs/ci-observability.md) for the read-only `devxkit ci observe` contract.

## Legacy boundaries

- `devxkit dotfiles ...` and `devxkit profile ...` are compatibility integrations,
  not prerequisites for standalone DevXKit. `tools status` is project-first;
  mise-only tooling is optional and legacy.
- Chezmoi, global mise, and the old `scripts/profile-current.sh` Dotfiles path
  are retired; current WorkstationKit uses Nix/Home Manager/sops-nix.
- The catalog marks legacy commands and capabilities clearly; absence of a
  legacy tool is not a failure.

## Generated artifacts

- `.agents/context/` is generated by `devxkit context build`; it should be ignored.
- `.agent-runs/` is generated by `devxkit agent slice prepare`; it should be ignored.
- Do not commit generated context or run directories.
