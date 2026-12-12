# Contributing

DevXKit is developed at [`jesuserro/devxkit`](https://github.com/jesuserro/devxkit)
and licensed under [Apache-2.0](LICENSE). Contributions are welcome through
issues and pull requests. Submit only material you have permission to publish
and contribute under this license.

Read `AGENTS.md` and `.project.toml`. Work on one isolated branch/worktree with
one authoritative writer. Keep portable operations here and workstation
configuration in the consumer repository. Use synthetic fixtures, reserved
example domains and disposable local resources; never include personal
transcripts, live credentials, private service data or raw agent payloads.

For a contribution, explain the behavior and its validation.
Identify copied or adapted code, its source revision, license and retained
notices. Disclose substantive AI assistance and review its output. Do not
assume dependencies share this project's license.

Run fast, focused native checks for the change and complete any applicable
local-only validation obligations. Report the checks with the contribution.
GitHub Actions runs exhaustive PR validation and wheel smoke. Required
hosted checks and maintainer review govern integration.

The exhaustive local commands, exact-head runner and disposable wheel smoke
are available in [standalone validation](docs/validation.md) for explicit
local validation. Publication, remote settings and host activation require
separate maintainer authorization.
Report vulnerabilities through [SECURITY.md](SECURITY.md), without posting
secrets or exploit details in an issue or PR.
