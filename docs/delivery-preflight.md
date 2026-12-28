# Delivery preflight

Run from the assigned Git worktree before implementation, before committing
and again before push. Use the same environment as the Git writer.

```bash
devxkit delivery preflight --json
devxkit delivery preflight --github --json
```

Before launching a worker, the Director can preview the local checks. The
worker repeats them in its own terminal before editing. A launcher may use a
different Git environment. Check `author.gh007`, `committer.gh007` and
`history` separately. For a task requiring noreply identities, resolve any
non-pass in those checks with the operator before committing. The offline
overall verdict remains unknown because it skips GitHub.

For an approved temporary override, supply both `GIT_AUTHOR_EMAIL` and
`GIT_COMMITTER_EMAIL` to the preflight and the commit in the same process
environment. Repeat the check if the writer or environment changes. Before
push, inspect the recorded range again with `--github` when authorized.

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
authentication.

For a GitHub origin, both modes check raw author and committer addresses for
up to 1,000 commits reachable from HEAD beyond the default branch tip.
Without a verified GitHub tip, preflight uses cached `origin/HEAD` or
`origin/main`. These refs can be stale. With neither, it checks HEAD alone
and leaves history unknown. The topic branch's upstream can be missing or
stale after a rebase. The report identifies the base source and the roles
that need review. A missing tip object, shallow checkout or larger range
limits coverage. Review other remotes, source refs and multi-ref pushes
separately.

After a rebase or cherry-pick, rerun preflight from the linked worktree.
Git can preserve the original author and record a new committer. A temporary
override can expire while the recorded address stays in the commit.
If either role needs review, verify the approved GitHub noreply identity
and confirm which commits are unpublished. With operator approval, record
`git rev-parse 'HEAD^{tree}'` before correcting only those unpublished
identities. Repeat the command afterward and require an exact hash match.
Rerun preflight before pushing.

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

## Native checks before push or protected staging

1. Read the actual repository CI workflow, Makefile or native validation
   contract. Select the applicable commands explicitly. Avoid automatic
   execution of commands from documentation.
2. Run cheap native format, lint and type checks where applicable, plus
   targeted tests and all required local checks on the exact candidate.
   Focused pytest results cover only the selected tests.
3. Record worktree, branch, base, HEAD, candidate tree or diff and untracked
   inputs, commands, elapsed times and exit codes. Recheck affected inputs
   after edits and verify the tested identity before handoff.
4. When practical, wait for hosted PASS on the exact PR head and base before
   protected deployment. Retain the repository's publication requirements.

## Focused pre-push review for fixed artifacts and protected paths

Use this checklist when a task changes a pinned dependency, its download URL,
checksum, filename, build input, lockfile or a protected/historical path.
Run it in the assigned checkout before handing the commit to the publisher.

1. Establish the exact base and proposed HEAD, inspect the entire change and
   any uncommitted inputs, and read the project's validation contract.

   ```bash
   devxkit agent preflight --local-only --json
   devxkit project doctor --json
   devxkit delivery preflight --json
   git rev-parse HEAD
   git diff --name-status "$base_sha" HEAD  # set base_sha to the assigned full SHA
   git diff --name-status HEAD
   git ls-files --others --exclude-standard
   ```

2. Locate the project's existing path guards and tests using the changed
   path and its previous name (including CI/build scripts and historical
   fixtures). Run the specific path-contract test with the project's native
   test runner. A frozen path can deliberately include a literal URL or pin;
   even a same-version URL change can violate it. Preserve the contract or
   obtain explicit authority to revise it. Do not silently rewrite history
   or weaken a failing guard to make CI pass.
3. Independently validate the exact artifact that the build would consume.
   Determine the expected SHA-256 from the reviewed pin and trusted upstream
   release evidence; confirm the exact artifact variant, URL and version.
   Fetch only if authorized, into a disposable directory, using the same
   resolver/URL and redirect behavior as the build. For an authorized public
   HTTPS artifact, the following is an example of a bounded check (set
   `artifact_url` and `expected_sha256` from the reviewed contract first).

   ```bash
   (
     set -eu
     : "${artifact_url:?set reviewed HTTPS URL}"
     : "${expected_sha256:?set reviewed SHA-256}"
     tmp=$(mktemp -d)
     trap 'rm -rf -- "$tmp"' EXIT
     curl --fail --silent --show-error --location --proto '=https' \
       --proto-redir '=https' --max-time 120 --output "$tmp/artifact" "$artifact_url"
     sha256sum "$tmp/artifact"
     printf '%s  %s\n' "$expected_sha256" "$tmp/artifact" | sha256sum --check --strict
   )
   ```

   If the build uses a different resolver, use its existing focused artifact
   check instead. On a mismatch, discard the untrusted bytes, record expected
   and observed hashes and investigate provenance with the publisher. Never
   update the pin to the unexpected hash simply to pass CI. An authoritative
   editor/publisher copy with the original hash can establish provenance,
   but the project's selected retrieval path still needs verification.
4. Run the existing focused regression/build checks covering these
   inputs, plus applicable project-local obligations. Record exact SHA,
   paths, commands, exit codes, hash comparison, and unresolved checks.
   Recheck affected inputs after edits; a successful path test cannot prove
   artifact integrity and a matching hash cannot prove path compatibility.

   ```bash
   devxkit delivery status --json
   ```

   This is static local readiness evidence. Once publication is authorized
   and a PR exists, the Director uses `devxkit delivery gate --pr N --json`
   for the exact hosted head/base and later merge sentinel. Keep normal
   required CI. The checklist does not execute project commands automatically
   or require a duplicate exhaustive CI run.
