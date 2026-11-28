#!/usr/bin/env bash
# Resident DIL Herdr bridge for jesuserro.cockpit.
# Must run inside a real Herdr pane (HERDR_ENV=1). Never exports/spoofs that env.

set -u

TAB_LABEL='🌉 DIL'

_herdr_bin() {
	if [[ -n "${HERDR_BIN_PATH:-}" ]]; then
		printf '%s\n' "${HERDR_BIN_PATH}"
		return 0
	fi
	printf '%s\n' "herdr"
}

_rename_tab_best_effort() {
	local tab_id="${HERDR_TAB_ID:-}"
	if [[ -z "${tab_id}" || "${tab_id}" =~ [[:space:]] ]]; then
		return 0
	fi
	local bin
	bin="$(_herdr_bin)"
	"${bin}" tab rename "${tab_id}" "${TAB_LABEL}" >/dev/null 2>&1 || true
}

_resolve_repo_root() {
	local plugin_root
	if [[ -n "${HERDR_PLUGIN_ROOT:-}" ]]; then
		plugin_root="${HERDR_PLUGIN_ROOT}"
	else
		plugin_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || return 1
	fi
	# plugin lives at <repo>/integrations/herdr/jesuserro-cockpit
	(cd "${plugin_root}/../../.." && pwd) || return 1
}

if [[ "${HERDR_ENV:-}" != "1" ]]; then
	printf '%s\n' "ERROR: DIL bridge must run inside Herdr (HERDR_ENV=1). Refusing to spoof." >&2
	exit 1
fi

_rename_tab_best_effort
REPO_ROOT="$(_resolve_repo_root)"
cd "${REPO_ROOT}" || exit 1

# Prefer workspace-local dogfood launcher when present.
if [[ -f "${REPO_ROOT}/pyproject.toml" && -d "${REPO_ROOT}/src/devxkit" ]]; then
	exec uv run --project "${REPO_ROOT}" devxkit agent dispatch bridge "$@"
fi
exec devxkit agent dispatch bridge "$@"
