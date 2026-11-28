#!/usr/bin/env bash
# One-shot Herdr startup reconciler for the resident DIL bridge.
# Herdr owns HERDR_ENV and the socket context; this script never synthesizes them.

set -u

_resolve_repo_root() {
	local plugin_root
	if [[ -n "${HERDR_PLUGIN_ROOT:-}" ]]; then
		plugin_root="${HERDR_PLUGIN_ROOT}"
	else
		plugin_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || return 1
	fi
	(cd "${plugin_root}/../../.." && pwd) || return 1
}

if [[ "${HERDR_ENV:-}" != "1" ]]; then
	printf '%s\n' "ERROR: DIL bridge ensure requires real HERDR_ENV=1. Refusing to spoof." >&2
	exit 1
fi

REPO_ROOT="$(_resolve_repo_root)" || exit 1
cd "${REPO_ROOT}" || exit 1

# Herdr startup hooks are one-shot reconcilers. The ensured pane owns residency.
if [[ -f "${REPO_ROOT}/pyproject.toml" && -d "${REPO_ROOT}/src/devxkit" ]]; then
	exec uv run --project "${REPO_ROOT}" devxkit agent dispatch bridge-ensure --json
fi
exec devxkit agent dispatch bridge-ensure --json
