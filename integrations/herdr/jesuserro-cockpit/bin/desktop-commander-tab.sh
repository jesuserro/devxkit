#!/usr/bin/env bash
# Plugin-owned Desktop Commander tab launcher for jesuserro.cockpit.
# Best-effort rename of the enclosing Herdr tab, then exec the proven DC remote.
# Paths are relative to the plugin root (Herdr cwd); no absolute home paths.

set -u

TAB_LABEL='🟢 DC'
DC_PKG='@wonderwhy-er/desktop-commander@latest'

_herdr_bin() {
	if [[ -n "${HERDR_BIN_PATH:-}" ]]; then
		printf '%s\n' "${HERDR_BIN_PATH}"
		return 0
	fi
	printf '%s\n' "herdr"
}

_rename_tab_best_effort() {
	local tab_id="${HERDR_TAB_ID:-}"
	# Require a non-empty tab id (Herdr form is typically workspace-qualified, e.g. w1:t2).
	if [[ -z "${tab_id}" ]]; then
		return 0
	fi
	# Reject whitespace-only / control-laden values without inventing a strict schema.
	if [[ "${tab_id}" =~ [[:space:]] ]]; then
		return 0
	fi
	local bin
	bin="$(_herdr_bin)"
	# Rename must never block Desktop Commander startup.
	"${bin}" tab rename "${tab_id}" "${TAB_LABEL}" >/dev/null 2>&1 || true
}

_rename_tab_best_effort
exec npx "${DC_PKG}" remote
