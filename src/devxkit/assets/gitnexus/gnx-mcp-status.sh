#!/usr/bin/env bash
# Read-only GitNexus MCP process status (PID, CWD, parent, duplicates).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOTFILES_DIR="${DOTFILES_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
# shellcheck source=scripts/lib/gitnexus_mcp_diagnostics.sh
source "${SCRIPT_DIR}/lib/gitnexus_mcp_diagnostics.sh"

gitnexus_mcp_status_print
