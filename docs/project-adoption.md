# Adopt DevXKit in a project

1. Install DevXKit as a Python CLI with `uv tool install`.
2. Copy `templates/project/.project.toml` to the project root and tailor it.
3. Add `.agents/context/` and `.agent-runs/` to `.gitignore`. Do not ignore the
   entire `.agents/` directory because project-local skills may be versioned.
4. Run `devxkit project doctor` and `devxkit context build --dry-run`.
5. Optionally include `mk/devxkit-project.mk` or paste the Make snippet.

The `.project.toml` file is the operational contract. It must not contain
secrets, DSNs, passwords, or tokens. Database connection values remain in the
environment named by `[db].url_env`.

Make aliases are optional. Direct `devxkit` commands are the standard consumer
path and do not assume where DevXKit source is checked out.
