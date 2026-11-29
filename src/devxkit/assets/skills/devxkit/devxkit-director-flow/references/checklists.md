# Director checklists

## Kickoff
- [ ] Authorized repos, agents, Git/PR/merge/release/cleanup rights and stop boundary written down
- [ ] Tasks listed with dependencies; first wave write-sets proven disjoint
- [ ] Per task: repo, base SHA, branch, worktree, writer, allowed paths, stop point
- [ ] Agent availability verified or recorded as unknown; no paid fallback
- [ ] No Cursor IDE, no implicit second agent, bridge or watcher

## Dispatch
- [ ] Worktree is new/clean (or its starting diff recorded) and owned by one writer
- [ ] Prompt names scope, forbidden actions, validation commands, evidence to return
- [ ] Canonical Herdr session resolved and recorded at preflight
- [ ] One observer per task, bound right after launch (exact session id + cwd), returned workspace/tab verified; failure reported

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
- [ ] Native validation run on the exact HEAD
- [ ] PR HEAD SHA = tested SHA; all required checks green (none skipped/missing)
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
