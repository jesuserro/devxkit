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

Run the canonical gate:

```bash
uv lock --check
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked ty check
uv run --locked pytest
```

Build a wheel and run `tests/standalone/clean_home_check.sh` in a disposable
validation environment as described in [standalone validation](docs/validation.md).
Local checks do not replace PR CI or maintainer review. Publication, remote
settings and host activation require separate maintainer authorization.
Report vulnerabilities through [SECURITY.md](SECURITY.md), without posting
secrets or exploit details in an issue or PR.
