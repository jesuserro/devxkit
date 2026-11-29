# Distributed workers (`devxkit workers`)

`devxkit workers` answers one question with evidence over an **explicit
allowlist of declared profiles**: *what is the exact state of another
declared checkout — this machine or one SSH host alias — and, when explicitly
confirmed, does the exact-revision CI contract pass there?* It launches no
agent, starts no daemon, opens no listener, discovers nothing, distributes
no secrets and never runs an arbitrary remote shell.

Task authority stays with GitHub issues; worktree ownership stays with
[`devxkit route`](routing.md) on the host that owns the checkout; the event
ledger ([events](events.md)) stays the evidence ledger. `devxkit workers`
is strictly **non-owning**: no command here claims, transfers or takes over
a reservation, and no takeover can happen through it.

## Declared profiles (`[devxkit.workers]`)

Nothing exists unless it is declared in `.project.toml` (or a file passed
with `--profiles`). A missing table is a refusal, and there are no defaults.

```toml
[devxkit.workers]
schema_version = 1

[[devxkit.workers.profiles]]
name = "lab-a"                  # bounded lower-case identifier
transport = "ssh"               # local | ssh
host = "lab-a"                  # explicit SSH alias from your ~/.ssh/config
path = "/srv/checkouts/devxkit" # the exact checkout root on that host

[[devxkit.workers.profiles]]
name = "second-local"
transport = "local"
path = "/home/user/devxkit-wt-other"
```

Validation is deliberately stricter than a path parser: `host` must be a
bare alias (`[A-Za-z0-9._-]`) — `user@host`, ports, slashes, spaces and
option syntax are refused, so a profile can never smuggle SSH connection
details or options into the transport. `path` must be an absolute POSIX
path whose segments contain only `[A-Za-z0-9._-]` — no spaces, no shell
metacharacters — and are never exactly `.` or `..` (dot-leading *directories*
such as `/home/u/.agent-runs/repo` are fine; only the traversal segments are
refused). A declared path is injection-proof *by construction*: it cannot
quote, pipe, comment or escape the fixed command templates it is
interpolated into, and the same check is re-run defensively at
template-build time. At most 16 profiles; unknown keys, duplicates, symlinks
and files over 64 KiB are refused.

## Transports

- **`local`** runs native argv subprocesses directly in the declared
  checkout on this machine. No shell, no `cd`, no SSH.
- **`ssh`** uses the existing system `ssh` client against the declared
  alias only, always forced noninteractive:
  `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10
  -- <alias> <fixed command>`. `BatchMode` means a password prompt can never
  appear — an unauthenticated host fails; `StrictHostKeyChecking=yes` is
  strict noninteractive host-key checking; the alias is a single argv
  element; no `-o`, port or command is ever accepted from the caller.

Every transport call is bounded: a hard timeout that terminates the whole
process group (SIGTERM, then SIGKILL), and a 256 KiB output cap that fails
closed — a probe whose stream exceeds the cap is *unverifiable*, never a
silently partial parse. The child environment drops credential-looking
variable names (same rule as the CI runner); no credential is read,
forwarded or printed. An ssh exit 255, a connection failure or a timeout is
classified as **transport failure**, which proves nothing either way.

## Commands

| Command | Effect |
|---------|--------|
| `devxkit workers plan [--profiles PATH] [--json]` | Read-only listing of declared profiles and the exact fixed commands each may use. Refuses (exit 1) when nothing is declared. |
| `devxkit workers status --profile NAME [--expected-head SHA] [--timeout S] [--json]` | Read-only probe: transport health plus exact checkout identity. |
| `devxkit workers run --profile NAME --expected-head SHA [--confirm] [--timeout S] [--json]` | Dry run by default; with `--confirm`, execute the fixed exact-revision CI contract. |
| `devxkit workers evidence --profile NAME [--run-id ID] [--json]` | Read-only retrieval of the target's latest local CI evidence (log digests only). |

Exit codes: `0` verified ok (for `run`: parsed CI PASS at the expected
HEAD), `1` explicit refusal or verified non-PASS, `3` **unknown** —
transport error, timeout or unparseable answer; nothing is claimed,
`2` usage error.

## The closed probe set (`status`)

`status` sends exactly six fixed git commands — root, common dir, HEAD,
branch, status, origin URL — over the profile's transport; the only
interpolated part is the already-validated path. Nothing is enumerated,
scanned or fingerprinted beyond the declared checkout. The payload keeps
verdicts distinct:

- `probe.verdict`: `reachable` | `transport_error` | `timeout` |
  `start_error` — transport reachability is not process evidence, quota
  health or task PASS.
- `checkout.verdict`: `verified` only when git root **equals** the declared
  path, HEAD is an exact full SHA, and status was fully read (a capped
  status stream makes the checkout explicitly `unreadable`:
  `status_output_exceeded_cap`). `mismatch` for a root or `--expected-head`
  mismatch, `unreadable` when identity cannot be read.
- Recorded identity: root, common dir, HEAD, branch/detached, dirty count
  and first 50 entries, origin URL, and `origin_matches_caller` — the
  origin URL normalized to `owner/repo` and compared with the caller's own
  origin. `None` means one side has no origin, not a match.

## Execution (`run`): one fixed command, explicit confirmation

`run` never accepts a command. The only executable worker command is the
existing exact-revision CI contract:

```bash
# ssh transport (remote string, fixed template):
cd /srv/checkouts/devxkit && devxkit ci run --expected-head <full-sha> --json
# local transport (argv, no shell, cwd = declared path):
devxkit ci run --expected-head <full-sha> --json
```

Sequence, always:

1. **Verify first, read-only.** The probe must be `reachable` and the
   checkout `verified` on the exact `--expected-head` (full SHA required)
   with a clean tree. A transport that cannot answer is exit 3 (unknown);
   a mismatched or dirty checkout is exit 1 with nothing executed.
2. **Dry run by default.** Without `--confirm`, the payload shows the exact
   fixed command (`would_execute`) and executes nothing.
3. **`--confirm` executes exactly that command.** The only writes it can
   cause are the target's own private CI evidence directory
   (`devxkit ci run` refuses dirty trees, detects drift and stops at first
   failure); nothing else on the target is written, and the worktree itself
   is never modified by `workers`.

The result keeps a transport answer strictly separate from a CI verdict:

| Answer | Outcome | Exit |
|--------|---------|------|
| transport start failure, ssh 255, timeout | `start_error` / `transport_error` / `timeout`, `executed: false` | 3 |
| command ran, output not JSON (or capped) | `unknown` | 3 |
| parsed CI `refused` with reasons | `refused` | 1 |
| parsed CI `fail`/`timeout`/`drift`/`incomplete`, or `final_head` differs from expected | `failed` | 1 |
| parsed complete `pass` with `final_head == expected` … and HEAD still there on re-probe | `pass`, `basis: parsed_ci_result_json` | 0 |

A transport exit of 0 is **never** treated as validation PASS (the payload
says so in `note`), and a PASS whose HEAD moves by the re-probe is
`post_run_head_drift`, never PASS. The recorded CI view is bounded: result,
state, run id, expected/final head, config digest, per-step status/exit
codes — never raw logs.

## Evidence retrieval (`evidence`)

`evidence` reuses the target's own `devxkit ci status --json` (plus an
allowlist-shaped `--run-id`): log digests only, raw logs stay on the target.
Exit 0 only when evidence was found **and** proves a complete local PASS at
the target's current HEAD — a found-but-failing or stale run exits 1;
a transport failure exits 3.

## One writer, no takeover

`workers` observes; it never governs. No command here reads or writes a
`route` reservation, signals a process, or decides that a previous writer is
gone — handoff authority stays with `route handoff` and its proven-stop
verdict on the owning host. Running `workers run` against a checkout does
not make you its writer: it validates the committed contract there and
leaves ownership untouched. Remote agent processes are **not** observed
(that would require arbitrary remote shell access, which this tool refuses
by design), so a busy remote writer is invisible here — see limits.

## What is deliberately absent

No host discovery, port scan or fingerprinting; no daemon, watcher or
automatic launch; no internet-facing listener (ssh is client-only); no
remote secret or credential distribution; no arbitrary remote shell or
`--command` option; no model calls (nothing here invokes an agent CLI);
no writes outside the declared checkout's own CI evidence directory.

## Limits

- **Real second-host execution is unverified on this workstation.** The
  current WSL environment has an OpenSSH client but no configured SSH
  host aliases (`~/.ssh/config` absent) and an inactive/absent `ssh.service`;
  the suite therefore verifies the SSH transport through a fake `ssh`
  executable that asserts the forced options and answers the fixed
  templates, plus a *real* local same-contract `devxkit ci` execution in a
  disposable Git fixture. Live two-host behavior stays unverified until an
  explicitly authorized host alias is provided; this is a limitation, not
  production readiness.
- The fake-ssh tests configure no SSH server, touch no `~/.ssh` state and
  contact no network.
- A remote checkout's identity is verified as *git root == declared path*
  plus full SHA HEAD and origin comparison when both sides have one; it is
  not a cryptographic proof that both checkouts share history.
- Remote process/ownership evidence, quota health and hosted CI are not
  observed by `workers`; each remains its own contract.
- The transport cap (256 KiB) and timeouts bound one command at a time; a
  very large dirty status is refused as unverifiable rather than sampled.
- Windows is unsupported (process-group semantics); the ssh transport
  assumes a POSIX remote shell for the fixed `cd && devxkit ci …`
  template.
