# Delivery preflight

Run from the intended Git worktree before implementation and again before
handoff if its identity, credentials or commits change.

```bash
devxkit delivery preflight --json
devxkit delivery preflight --github --json
```

The default run checks for Git and GitHub CLI, a Git worktree, and a single
GitHub.com push URL on `origin`. It uses `git var` for the effective author
and committer identities, including Git's environment overrides. It reports
the visible config keys and their scopes (system, global, local, worktree or
command), plus the names of relevant environment variables that are set.
These are provenance clues. Git determines the effective values. Reports
omit names from commit identities, addresses, config paths and values, remote
URLs, credentials, and subprocess diagnostics.

`--github` reads the authenticated GitHub.com login, the origin repository's
reported push permission, and the remote default branch tip with bounded GET
requests. The permission is evidence for the GitHub CLI account. Git transport
credentials and branch rules are separate. A failed or malformed API read
leaves the affected check unknown unless GitHub explicitly rejects
authentication. The history check examines raw author and committer addresses
for up to 1,000 commits reachable from local HEAD beyond the observed default
branch tip. A missing tip object, shallow checkout, or larger range makes
complete history evidence unavailable. This scope covers prospective delivery
of HEAD to origin. A different remote, source ref or multi-ref push needs its
own review.

A GitHub noreply address in a documented format passes the address exposure
check. An ordinary address could be private and yields unknown. Missing or
invalid effective identity yields HOLD. GitHub documents GH007 blocking in
terms of the latest commit's author and an enabled account privacy setting.
DevXKit also checks the committer and earlier commits for address exposure.
The account's block-push privacy setting is always unknown in the report.
[GitHub push privacy](https://docs.github.com/en/account-and-profile/how-tos/email-preferences/blocking-command-line-pushes-that-expose-your-personal-email-address)
[GitHub noreply formats](https://docs.github.com/en/account-and-profile/reference/email-addresses-reference#your-noreply-email-address)

PASS exits 0 when all scoped prerequisites are evidenced. HOLD exits 1 for a
known blocker. Unknown exits 2 for incomplete or ambiguous evidence, including
an offline run with otherwise valid local prerequisites. This is diagnostic
evidence for the Director. Workspace identity belongs to `agent preflight`,
validation and CI to `delivery status` and `delivery gate`, and release
readiness to `release plan`. Git identity and workstation configuration remain
operator-owned. The command performs no push, fetch, identity repair or config
write.
