#!/usr/bin/env bash
# GitNexus MCP process diagnostics, dedupe suggestions, and pending refresh markers.
# Read-only by default; never invoked from hooks to kill processes or delete locks.

GITNEXUS_REFRESH_PENDING_FILE="${GITNEXUS_REFRESH_PENDING_FILE:-.git/gitnexus-refresh-pending}"
GITNEXUS_REFRESH_PENDING_COMMAND="${GITNEXUS_REFRESH_PENDING_COMMAND:-gnx-analyze-here --skip-agents-md}"

_gnx_mcp_realpath() {
	local path="$1"
	[[ -n "$path" ]] || return 1
	if command -v readlink >/dev/null 2>&1; then
		readlink -f "$path" 2>/dev/null || printf '%s\n' "$path"
	else
		printf '%s\n' "$path"
	fi
}

_gnx_mcp_canonical_bin() {
	local canonical="${GITNEXUS_CANONICAL_BIN:-$HOME/.local/bin/gitnexus}"
	local helper_dir
	helper_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	if [[ -r "${helper_dir}/gitnexus_canonical.sh" ]]; then
		# shellcheck source=gitnexus_canonical.sh
		source "${helper_dir}/gitnexus_canonical.sh"
		canonical="$(gitnexus_canonical_bin)"
	fi
	_gnx_mcp_realpath "$canonical" 2>/dev/null || printf '%s\n' "$canonical"
}

_gnx_mcp_is_canonical_mcp_cmd() {
	local cmdline="$1" canonical_bin candidate="" i
	local -a tokens=()
	canonical_bin="$(_gnx_mcp_canonical_bin)"
	read -r -a tokens <<<"$cmdline"
	# Native launcher uses node <canonical symlink> mcp; compare resolved
	# executable identity, not a substring of unrelated shell arguments.
	[[ "${#tokens[@]}" -gt 0 ]] || return 1
	if [[ "${tokens[0]##*/}" == node || "${tokens[0]##*/}" == nodejs ]]; then
		i=1
	else
		i=0
	fi
	candidate="${tokens[$i]:-}"
	[[ -n "$candidate" && "${tokens[$((i + 1))]:-}" == mcp ]] || return 1
	[[ "$(_gnx_mcp_realpath "$candidate")" == "$canonical_bin" ]]
}

_gnx_mcp_guess_parent_client() {
	local ppid="$1" cmdline="$2" parent_cmd="" ancestor_cmd=""
	[[ -n "$ppid" && "$ppid" != "0" && -r "/proc/${ppid}/cmdline" ]] || {
		printf 'unknown\n'
		return 0
	}
	parent_cmd="$(tr '\0' ' ' <"/proc/${ppid}/cmdline" 2>/dev/null || true)"
	ancestor_cmd="${parent_cmd} ${cmdline}"

	if [[ "$ancestor_cmd" == *[Cc]odex* ]]; then
		printf 'Codex/Cursor\n'
	elif [[ "$ancestor_cmd" == *cursor-server* || "$ancestor_cmd" == *".cursor-server"* ]]; then
		printf 'Cursor server\n'
	elif [[ "$ancestor_cmd" == *[Cc]ursor* ]]; then
		printf 'Cursor\n'
	elif [[ "$ancestor_cmd" == *vscode* || "$ancestor_cmd" == *VS*Code* ]]; then
		printf 'VS Code\n'
	else
		printf 'unknown\n'
	fi
}

_gnx_mcp_process_cwd() {
	local pid="$1"
	if [[ -r "/proc/${pid}/cwd" ]]; then
		_gnx_mcp_realpath "/proc/${pid}/cwd" 2>/dev/null || printf 'unknown\n'
	else
		printf 'unknown\n'
	fi
}

_gnx_mcp_process_rss_mb() {
	local pid="$1" rss_kb=""
	if [[ -r "/proc/${pid}/status" ]]; then
		rss_kb="$(awk '/^VmRSS:/ {print $2}' "/proc/${pid}/status" 2>/dev/null || true)"
		if [[ -n "$rss_kb" && "$rss_kb" =~ ^[0-9]+$ ]]; then
			printf '%s MB\n' "$(((rss_kb + 512) / 1024))"
			return 0
		fi
	fi
	printf '?\n'
}

_gnx_mcp_run_ps_lines() {
	if [[ -n "${GITNEXUS_MCP_PS_CMD:-}" ]]; then
		# shellcheck disable=SC2090
		bash -c "${GITNEXUS_MCP_PS_CMD}" 2>/dev/null || true
	elif [[ -n "${GITNEXUS_MCP_PROCESS_FIXTURE:-}" ]]; then
		printf '%s\n' "${GITNEXUS_MCP_PROCESS_FIXTURE}"
	else
		if command -v pgrep >/dev/null 2>&1; then
			pgrep -af 'gitnexus mcp' 2>/dev/null || true
		else
			ps aux 2>/dev/null | grep -Ei 'gitnexus mcp' | grep -v grep || true
		fi
	fi
}

# Parse ps/pgrep line: "<pid> <rest of cmdline>"
_gnx_mcp_parse_ps_line() {
	local line="$1"
	local pid="" cmdline=""
	[[ -z "$line" ]] && return 1
	if [[ "$line" =~ ^[[:space:]]*([0-9]+)[[:space:]]+(.*)$ ]]; then
		pid="${BASH_REMATCH[1]}"
		cmdline="${BASH_REMATCH[2]}"
	elif [[ "$line" =~ ^[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+([0-9]+)[[:space:]]+(.*)$ ]]; then
		pid="${BASH_REMATCH[1]}"
		cmdline="${BASH_REMATCH[2]}"
	else
		return 1
	fi
	[[ -n "$pid" && -n "$cmdline" ]] || return 1
	_gnx_mcp_is_canonical_mcp_cmd "$cmdline" || return 1
	printf '%s\t%s\n' "$pid" "$cmdline"
}

# Fixture line: pid|ppid|cwd|rss_mb|command
_gnx_mcp_parse_fixture_line() {
	local line="$1" pid="" ppid="" cwd="" rss="" cmdline=""
	[[ -z "$line" || "$line" == \#* ]] && return 1
	IFS='|' read -r pid ppid cwd rss cmdline <<<"$line"
	[[ -n "$pid" && -n "$cmdline" ]] || return 1
	_gnx_mcp_is_canonical_mcp_cmd "$cmdline" || return 1
	printf '%s\t%s\t%s\t%s\t%s\n' "$pid" "$ppid" "$cwd" "$rss" "$cmdline"
}

# Output TSV: pid ppid cwd parent_client rss command
gitnexus_mcp_collect_processes() {
	local line parsed="" pid="" cmdline="" ppid="" cwd="" parent="" rss=""
	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		if [[ -n "${GITNEXUS_MCP_PROCESS_FIXTURE:-}" ]]; then
			parsed="$(_gnx_mcp_parse_fixture_line "$line" || true)"
			[[ -n "$parsed" ]] || continue
			IFS=$'\t' read -r pid ppid cwd rss cmdline <<<"$parsed"
			parent="$(_gnx_mcp_guess_parent_client "$ppid" "$cmdline")"
			printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$pid" "$ppid" "$cwd" "$parent" "$rss" "$cmdline"
		else
			parsed="$(_gnx_mcp_parse_ps_line "$line" || true)"
			[[ -n "$parsed" ]] || continue
			IFS=$'\t' read -r pid cmdline <<<"$parsed"
			ppid="$(awk '{print $4}' "/proc/${pid}/stat" 2>/dev/null || printf '0')"
			cwd="$(_gnx_mcp_process_cwd "$pid")"
			parent="$(_gnx_mcp_guess_parent_client "$ppid" "$cmdline")"
			rss="$(_gnx_mcp_process_rss_mb "$pid")"
			printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$pid" "$ppid" "$cwd" "$parent" "$rss" "$cmdline"
		fi
	done < <(_gnx_mcp_run_ps_lines)
}

gitnexus_mcp_resolve_repo_root() {
	git rev-parse --show-toplevel 2>/dev/null || true
}

# Sets: GNX_MCP_PROC_COUNT, GNX_MCP_DUPLICATE, GNX_MCP_PREFERRED_PID, GNX_MCP_PREFERRED_CWD,
#       GNX_MCP_STALE_PID, GNX_MCP_STALE_CWD, GNX_MCP_CANONICAL_CMD
gitnexus_mcp_analyze_duplicates() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"
	local home_real="" repo_real="" line="" pid="" ppid="" cwd="" parent="" rss="" cmdline=""
	local -a all_pids=() repo_match_pids=() home_match_pids=()
	local canonical_cmd=""

	GNX_MCP_PROC_COUNT=0
	GNX_MCP_DUPLICATE=0
	GNX_MCP_PREFERRED_PID=""
	GNX_MCP_PREFERRED_CWD=""
	GNX_MCP_STALE_PID=""
	GNX_MCP_STALE_CWD=""
	GNX_MCP_CANONICAL_CMD="${GITNEXUS_CANONICAL_BIN:-$HOME/.local/bin/gitnexus} mcp"

	[[ -n "$repo_root" ]] || return 0
	repo_real="$(_gnx_mcp_realpath "$repo_root")"
	home_real="$(_gnx_mcp_realpath "$HOME")"
	canonical_cmd="$(_gnx_mcp_canonical_bin) mcp"
	GNX_MCP_CANONICAL_CMD="$canonical_cmd"

	while IFS=$'\t' read -r pid ppid cwd parent rss cmdline; do
		[[ -n "$pid" ]] || continue
		all_pids+=("$pid")
		local cwd_real=""
		cwd_real="$(_gnx_mcp_realpath "$cwd" 2>/dev/null || true)"
		if [[ -n "$cwd_real" && "$cwd_real" == "$repo_real" ]]; then
			repo_match_pids+=("$pid")
			GNX_MCP_PREFERRED_PID="$pid"
			GNX_MCP_PREFERRED_CWD="$cwd"
		fi
		if [[ -n "$cwd_real" && "$cwd_real" == "$home_real" && "$repo_real" != "$home_real" ]]; then
			home_match_pids+=("$pid")
			GNX_MCP_STALE_PID="$pid"
			GNX_MCP_STALE_CWD="$cwd"
		fi
	done < <(gitnexus_mcp_collect_processes)

	GNX_MCP_PROC_COUNT="${#all_pids[@]}"
	((${#all_pids[@]} > 1)) && GNX_MCP_DUPLICATE=1

	if ((${#repo_match_pids[@]} > 1)); then
		GNX_MCP_STALE_PID=""
		GNX_MCP_STALE_CWD=""
	fi
	if ((${#repo_match_pids[@]} != 1)); then
		GNX_MCP_PREFERRED_PID=""
		GNX_MCP_PREFERRED_CWD=""
	fi
	if ((${#home_match_pids[@]} != 1)); then
		GNX_MCP_STALE_PID=""
		GNX_MCP_STALE_CWD=""
	fi
	if [[ -n "$GNX_MCP_STALE_PID" && "$GNX_MCP_STALE_PID" == "$GNX_MCP_PREFERRED_PID" ]]; then
		GNX_MCP_STALE_PID=""
		GNX_MCP_STALE_CWD=""
	fi
}

gitnexus_mcp_status_print() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"
	local line="" pid="" ppid="" cwd="" parent="" rss="" cmdline=""
	local processes=""

	gitnexus_mcp_analyze_duplicates "$repo_root"
	processes="$(gitnexus_mcp_collect_processes)"

	if [[ -z "$processes" ]]; then
		printf 'No GitNexus MCP processes found.\n'
		return 0
	fi

	printf 'GitNexus MCP processes\n\n'
	printf '%-6s %-6s %-20s %-20s %-8s %s\n' 'PID' 'PPID' 'CWD' 'Parent/Client' 'RSS' 'Launcher'
	while IFS=$'\t' read -r pid ppid cwd parent rss cmdline; do
		[[ -n "$pid" ]] || continue
		printf '%-6s %-6s %-20s %-20s %-8s %s\n' \
			"$pid" "$ppid" "$cwd" "$parent" "$rss" "gitnexus mcp"
	done <<<"$processes"

	printf '\nSummary:\n'
	printf '%s\n' "- processes: ${GNX_MCP_PROC_COUNT}"
	printf '%s\n' "- canonical command: ${GNX_MCP_CANONICAL_CMD}"
	if [[ "$GNX_MCP_DUPLICATE" -eq 1 ]]; then
		printf '%s\n' '- duplicate: yes'
	else
		printf '%s\n' '- duplicate: no'
	fi
	if [[ -n "$GNX_MCP_PREFERRED_PID" ]]; then
		printf '%s\n' "- cwd match (not index ownership): PID ${GNX_MCP_PREFERRED_PID} (${GNX_MCP_PREFERRED_CWD})"
	fi
	if [[ -n "$GNX_MCP_STALE_PID" ]]; then
		printf '%s\n' "- home cwd (not proof of staleness): PID ${GNX_MCP_STALE_PID} (${GNX_MCP_STALE_CWD})"
	fi
}

gitnexus_mcp_dedupe_suggest() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"

	gitnexus_mcp_analyze_duplicates "$repo_root"

	if [[ "$GNX_MCP_PROC_COUNT" -le 1 ]]; then
		printf 'No duplicate GitNexus MCP processes detected.\n'
		return 0
	fi

	printf 'Multiple GitNexus MCP processes detected; no safe stale candidate from CWD alone.\n'
	printf 'Different clients may legitimately share the registry. Inspect exact index holders with devxkit gitnexus status --all.\n'
	printf 'Do not terminate a process solely because its CWD differs.\n'
}

gitnexus_refresh_pending_path() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"
	local configured="${GITNEXUS_REFRESH_PENDING_FILE:-.git/gitnexus-refresh-pending}"
	local git_dir=""
	[[ -n "$repo_root" ]] || return 1

	# Absolute override keeps an explicit marker location for tests/tooling.
	if [[ "$configured" == /* ]]; then
		printf '%s\n' "$configured"
		return 0
	fi

	# Default and ".git/..." forms resolve through the real git directory so linked
	# worktrees (where .git is a pointer file) still get a writable marker path.
	if [[ "$configured" == ".git/"* || "$configured" == "./.git/"* ]]; then
		git_dir="$(git -C "$repo_root" rev-parse --absolute-git-dir 2>/dev/null)" || return 1
		[[ -n "$git_dir" && -d "$git_dir" ]] || return 1
		printf '%s/%s\n' "$git_dir" "${configured##*/}"
		return 0
	fi

	printf '%s/%s\n' "$repo_root" "${configured#./}"
}

gitnexus_write_refresh_pending() {
	local reason="$1" commit="${2:-}" repo_root="${3:-$(gitnexus_mcp_resolve_repo_root)}"
	local marker_path="" timestamp="" marker_dir=""
	[[ -n "$repo_root" && -n "$reason" ]] || return 1
	marker_path="$(gitnexus_refresh_pending_path "$repo_root")" || return 1
	marker_dir="$(dirname -- "$marker_path")"
	[[ -d "$marker_dir" ]] || return 1
	timestamp="$(date -u +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || date -u)"
	cat >"$marker_path" <<EOF || return 1
timestamp=${timestamp}
reason=${reason}
command=${GITNEXUS_REFRESH_PENDING_COMMAND}
commit=${commit}
EOF
	[[ -f "$marker_path" ]] || return 1
}

gitnexus_read_refresh_pending_field() {
	local field="$1" repo_root="${2:-$(gitnexus_mcp_resolve_repo_root)}"
	local marker_path="" line="" key="" value=""
	marker_path="$(gitnexus_refresh_pending_path "$repo_root")" || return 1
	[[ -f "$marker_path" ]] || return 1
	while IFS= read -r line; do
		[[ "$line" == *"="* ]] || continue
		key="${line%%=*}"
		value="${line#*=}"
		if [[ "$key" == "$field" ]]; then
			printf '%s\n' "$value"
			return 0
		fi
	done <"$marker_path"
	return 1
}

gitnexus_clear_refresh_pending() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"
	local marker_path=""
	marker_path="$(gitnexus_refresh_pending_path "$repo_root")" || return 1
	[[ -f "$marker_path" ]] || return 0
	rm -f "$marker_path"
}

gitnexus_mcp_processes_active() {
	local processes=""
	processes="$(gitnexus_mcp_collect_processes)"
	[[ -n "$processes" ]]
}

# Recovery is scoped to THIS repository's index: an unrelated MCP server or a
# busy index elsewhere never blocks it (Dotfiles v1.0.73 evidence model).
# Busy, unverifiable or stale-lock (sidecar) states keep the marker and fail
# closed. Never signals a process, never deletes a lock or index file.
gitnexus_refresh_pending_run() {
	local repo_root="${1:-$(gitnexus_mcp_resolve_repo_root)}"
	local marker_path="" reason="" command="" analyze_fn="${2:-gitnexus_analyze_here}"
	local -a analyze_args=()
	local item=""

	[[ -n "$repo_root" ]] || {
		printf 'ERROR: not inside a Git repository.\n' >&2
		return 1
	}

	marker_path="$(gitnexus_refresh_pending_path "$repo_root")" || return 1
	if [[ ! -f "$marker_path" ]]; then
		printf 'No pending GitNexus refresh.\n'
		return 0
	fi

	reason="$(gitnexus_read_refresh_pending_field reason "$repo_root" || true)"
	command="$(gitnexus_read_refresh_pending_field command "$repo_root" || true)"
	[[ -n "$command" ]] || command="$GITNEXUS_REFRESH_PENDING_COMMAND"

	printf 'Pending GitNexus refresh (reason=%s).\n' "${reason:-unknown}"

	if ! declare -f gitnexus_refresh_preflight >/dev/null 2>&1; then
		printf 'UNKNOWN: per-index inspection helper unavailable; keeping pending marker.\n'
		return 1
	fi
	gitnexus_refresh_preflight "$repo_root"
	case "$GNX_PREFLIGHT" in
	ok) ;;
	busy | unknown)
		if [[ "$GNX_PREFLIGHT" == busy ]]; then
			printf 'BUSY: this index is in use; keeping pending marker. No process was terminated.\n'
		else
			printf 'UNKNOWN: index inspection incomplete; keeping pending marker.\n'
		fi
		for item in "${GNX_INDEX_REASONS[@]}"; do
			printf '  - %s\n' "$item"
		done
		printf 'Run devxkit gitnexus status --all or devxkit gitnexus mcp-status to inspect.\n'
		return 1
		;;
	sidecar)
		printf 'STALE_LOCK: recovery sidecar present without a holder (%s); keeping pending marker.\n' \
			"${GNX_PREFLIGHT_SIDECARS[*]}"
		printf 'Quiesce GitNexus clients and recover manually; DevXKit never removes locks or index files.\n'
		return 1
		;;
	*)
		printf 'UNKNOWN: unexpected preflight state; keeping pending marker.\n'
		return 1
		;;
	esac

	printf 'Index free: no exact holder or repo-scoped writer.\n'
	printf 'Trying pending refresh...\n'

	# Parse command into analyze args (strip leading gnx-analyze-here)
	read -r -a analyze_args <<<"${command#gnx-analyze-here}"
	if [[ "${analyze_args[0]:-}" == "--" ]]; then
		analyze_args=("${analyze_args[@]:1}")
	fi

	(
		cd "$repo_root" || exit 1
		"$analyze_fn" "${analyze_args[@]}"
	)
	local exit_code=$?

	if [[ "$exit_code" -eq 0 ]]; then
		gitnexus_clear_refresh_pending "$repo_root"
		printf 'Pending marker cleared.\n'
		return 0
	fi

	printf 'GitNexus refresh failed (exit %s); pending marker kept.\n' "$exit_code" >&2
	gitnexus_mcp_status_print "$repo_root"
	return "$exit_code"
}
