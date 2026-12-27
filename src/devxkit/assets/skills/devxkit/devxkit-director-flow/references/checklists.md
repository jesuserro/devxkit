# Director checklists

## Kickoff
- [ ] Authorized repos, agents, Git/PR/merge/release/cleanup rights and stop boundary written down
- [ ] Tasks listed with dependencies; first wave write-sets proven disjoint
- [ ] Per task: repo, base SHA, branch, worktree, writer, allowed paths, stop point
- [ ] Agent availability verified or recorded as unknown; no paid fallback
- [ ] Installed code-intelligence tools discovered; not required on every task
- [ ] No Cursor IDE, no implicit second agent, bridge or watcher

## Dispatch
- [ ] Worktree is new/clean (or its starting diff recorded) and owned by one writer
- [ ] Prompt names scope, forbidden actions, validation commands, evidence to return
- [ ] Personal Herdr-first opt-in: each implementer launched through DevXKit 1.19
  `devxkit herdr native-launch` in a dedicated Capacity task tab
- [ ] Personal Herdr-first opt-in: visible central terminal placement and actual
  native Agents status both verified before edits. Missing evidence is HOLD.
  Any headless fallback has explicit operator approval and a recorded gap.
- [ ] Legacy TUI opt-in: canonical Herdr session recorded and one observer bound
  to the exact session ID and cwd. Verify the returned workspace and tab.

## Handoff (relevo)
- [ ] Previous writer verified stopped (process identity proven gone; unreadable = HOLD)
- [ ] `devxkit route claim` / `handoff` run dry first; reservation matches worktree, task, HEAD
- [ ] HEAD, status, diff, test output preserved verbatim
- [ ] New writer receives evidence and the unchanged scope

## Recovery after an interrupted session
- [ ] Private checkpoint re-read; Git HEAD/status compared with the reviewed HEAD
- [ ] Writer liveness re-proven by `pid:starttime`; exact-head CI and event evidence re-read
- [ ] No promise to watch or notify; unknowns stated as HOLD

## Integration
- [ ] Diff reviewed against scope; nothing unrelated
- [ ] Focused native checks and applicable local obligations verified on the exact
  implementation revision, with exhaustive local evidence where required by policy
- [ ] Exact PR HEAD and base verified against all required green hosted checks
- [ ] Merge only if authorized; merged main SHA and sentinel verified
- [ ] Dependents rebased/started from the merged SHA

## Release and close
- [ ] Release only if in scope; plan/dry-run read first; human approval where required
- [ ] Tag/release identity verified; main synced and clean
- [ ] Issues/milestones closed; only integrated, clean, owned worktrees/branches removed
- [ ] Final report: evidence, limitations, residual work, HOLD items

## Report hygiene
- [ ] Live / log-only / task PASS stated separately
- [ ] Unknowns stated as unknown
- [ ] No personal data, private paths, tokens or transcripts
