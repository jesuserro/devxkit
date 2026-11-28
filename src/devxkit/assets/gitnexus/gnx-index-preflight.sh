#!/usr/bin/env bash
# Read-only per-index preflight for one repository (key=value lines on stdout).
# Never signals processes, never removes locks or index files.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
runtime_lib="${SCRIPT_DIR}/lib/gitnexus_runtime.sh"

if [[ $# -ne 1 || -z "${1:-}" ]]; then
	echo "usage: gnx-index-preflight.sh REPO_ROOT" >&2
	exit 2
fi
if [[ ! -r "$runtime_lib" ]]; then
	echo "ERROR: GitNexus runtime helper not found: ${runtime_lib}" >&2
	exit 1
fi
# shellcheck source=lib/gitnexus_runtime.sh
source "$runtime_lib"

gitnexus_refresh_preflight_print "$1"
