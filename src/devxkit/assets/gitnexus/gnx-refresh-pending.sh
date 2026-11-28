#!/usr/bin/env bash
# Recover a pending GitNexus index refresh when lock is free.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOTFILES_DIR="${DOTFILES_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
runtime_lib="${SCRIPT_DIR}/lib/gitnexus_runtime.sh"
diag_lib="${SCRIPT_DIR}/lib/gitnexus_mcp_diagnostics.sh"

if [[ ! -r "$runtime_lib" ]]; then
	echo "ERROR: GitNexus runtime helper not found: ${runtime_lib}" >&2
	exit 1
fi
# shellcheck source=scripts/lib/gitnexus_runtime.sh
source "$runtime_lib"
# shellcheck source=scripts/lib/gitnexus_mcp_diagnostics.sh
source "$diag_lib"

gitnexus_refresh_pending_run
