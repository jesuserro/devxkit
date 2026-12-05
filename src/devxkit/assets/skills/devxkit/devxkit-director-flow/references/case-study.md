# Anonymized case: three projects, one dependency chain

Projects (placeholders): `tool-core` (a CLI), `tool-config` (workstation
configuration consuming the CLI), `tool-site` (documentation, independent).
Authorization: implement, validate, open PRs and merge on green CI in all
three; release only `tool-core`; do not install or touch the live workstation.

1. **DAG.** `tool-core` change A → `tool-core` release → `tool-config` pin
   bump. `tool-site` is independent. Wave 1 = {core A, site}: different repos,
   no shared files, so parallel. `tool-config` waits.
2. **Identity.** Each task gets its own worktree from the current main SHA, a
   named branch and exactly one writer. Agent for core A: the CLI whose plan
   was confirmed available; for site: a lighter one. Quota of a third agent was
   unknown, so it was not used and the gap was reported.
3. **Observation.** In this legacy TUI opt-in example, each task had one
   bounded Herdr observer labelled by repo and task. Core A's observer showed log lines only; the Director did not claim
   the writer was alive or done.
4. **Stop and handoff.** The core writer hit a rate-limit error. The Director
   recorded the exact message, confirmed the process had exited, preserved
   HEAD/status/diff, and within the user's existing authorization handed the unchanged scope to
   another verified agent in the same worktree (never concurrently).
5. **Validation.** Native five-command gate on the exact HEAD; PR opened; CI
   ran on that SHA. A later fixup commit invalidated the first CI run, so the
   Director waited for the new run on the new SHA before merging.
6. **Merge and release.** Merge authorized and done after green exact-SHA CI;
   main sentinel verified. The release plan was read first; publication used
   the governed procedure within the user's existing release authorization.
7. **Wave 2.** `tool-config` started from the released version, bumped the pin,
   validated, merged. Its live activation was out of authority.
8. **Close.** Integrated worktrees removed after ownership and cleanliness
   checks. Final report: core PASS (exact SHA, CI, release), site PASS,
   config PASS in source; **HOLD** for live workstation activation (not
   authorized) and for the third agent's quota (unknown).
