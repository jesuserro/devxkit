#!/usr/bin/env bash
# Analyze the current Git repository with GitNexus (managed Node runtime).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOTFILES_DIR="${DOTFILES_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
runtime_lib="${SCRIPT_DIR}/lib/gitnexus_runtime.sh"

if [[ ! -r "$runtime_lib" ]]; then
	echo "ERROR: GitNexus runtime helper not found: ${runtime_lib}" >&2
	exit 1
fi
# shellcheck source=scripts/lib/gitnexus_runtime.sh
source "$runtime_lib"

if [[ "${1:-}" == "--" ]]; then
	shift
fi

if (($# > 0)); then
	gitnexus_analyze_here "$@"
else
	gitnexus_analyze_here --skip-agents-md
fi
