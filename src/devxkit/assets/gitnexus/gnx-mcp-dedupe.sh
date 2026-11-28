#!/usr/bin/env bash
# Suggest safe dedupe for duplicate GitNexus MCP processes (read-only; suggestion only).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOTFILES_DIR="${DOTFILES_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
# shellcheck source=scripts/lib/gitnexus_mcp_diagnostics.sh
source "${SCRIPT_DIR}/lib/gitnexus_mcp_diagnostics.sh"

gitnexus_mcp_dedupe_suggest
