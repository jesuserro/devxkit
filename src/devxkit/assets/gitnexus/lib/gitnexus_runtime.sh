#!/usr/bin/env bash
# Sourceable GitNexus runtime helpers for interactive aliases and repository hooks.

_gnx_analyze_log_has_lbug_lock() {
	local log_file="$1"
	grep -Eq 'Could not set lock|\.gitnexus/lbug|docs\.ladybugdb\.com/concurrency' "$log_file"
}

_gnx_print_lbug_lock_hint() {
	echo ""
	echo "GitNexus no pudo bloquear .gitnexus/lbug."
	echo "Puede haber otro GitNexus MCP/analyze usando el indice, o un lock stale."
	echo "Diagnostico seguro:"
	echo "  ps aux | grep -Ei 'gitnexus|ladybug|node' | grep -v grep"
	echo "Si hay procesos gitnexus activos, cierralos o espera a que terminen y reintenta."
	echo "Si no hay procesos activos y el fallo persiste, reinicia el IDE/MCP antes de limpiar el indice manualmente."
}

_gnx_analyze_has_flag() {
	local flag="$1"
	shift
	local arg
	for arg in "$@"; do
		[[ "$arg" == "$flag" ]] && return 0
	done
	return 1
}

# WorkstationKit is a Nix flake + Home Manager checkout (Chezmoi is retired there).
_gnx_is_dotfiles_checkout() {
	local repo_root="$1"
	[[ -f "${repo_root}/flake.nix" ]] &&
		[[ -f "${repo_root}/AGENTS.md" ]] &&
		[[ -f "${repo_root}/nix/modules/pkc.nix" ]] &&
		[[ -f "${repo_root}/docs/GITNEXUS_OPERATIONAL_POLICY.md" ]]
}

_gnx_apply_dotfiles_analyze_policy() {
	local repo_root="$1"
	shift

	_gnx_is_dotfiles_checkout "$repo_root" || return 1
	_gnx_analyze_has_flag "--index-only" "$@" && return 1
	_gnx_analyze_has_flag "--skip-skills" "$@" && return 1

	return 0
}

_gnx_run_gitnexus_analyze() {
	local gitnexus_bin="$1"
	shift

	local analyze_log exit_code=0
	analyze_log="$(mktemp "${TMPDIR:-/tmp}/gitnexus-analyze.XXXXXX")" || return 1

	(
		set -o pipefail
		"$gitnexus_bin" analyze "$@" 2>&1 | tee "$analyze_log"
	)
	exit_code=$?

	if [[ "$exit_code" -ne 0 ]] && _gnx_analyze_log_has_lbug_lock "$analyze_log"; then
		_gnx_print_lbug_lock_hint
	fi

	rm -f "$analyze_log"
	return "$exit_code"
}

_gnx_resolve_gitnexus_bin() {
	local npm_prefix="${NPM_CONFIG_PREFIX:-${DOTFILES_NPM_PREFIX:-$HOME/.npm-global}}"
	local canonical_bin="${HOME}/.local/bin/gitnexus"

	if [[ -x "$canonical_bin" ]]; then
		echo "$canonical_bin"
		return 0
	elif command -v gitnexus >/dev/null 2>&1; then
		command -v gitnexus
		return 0
	elif [[ -x "$npm_prefix/bin/gitnexus" ]]; then
		echo "$npm_prefix/bin/gitnexus"
		return 0
	fi

	echo "GitNexus is not installed or not on PATH" >&2
	echo "Install GitNexus with its supported npm installation method." >&2
	return 1
}

_gnx_with_managed_node_invoke() {
	local gitnexus_bin="$1"
	shift
	"$gitnexus_bin" "$@"
}

_gnx_with_managed_node_impl() {
	local runner="$1"
	shift
	local gitnexus_bin=""

	gitnexus_bin="$(_gnx_resolve_gitnexus_bin)" || return 1
	"$runner" "$gitnexus_bin" "$@"
}

_gnx_with_managed_node() {
	_gnx_with_managed_node_impl _gnx_with_managed_node_invoke "$@"
}

_gnx_analyze_with_managed_node() {
	_gnx_with_managed_node_impl _gnx_run_gitnexus_analyze "$@"
}

gitnexus_list_related_processes() {
	if command -v pgrep >/dev/null 2>&1; then
		pgrep -af '(/| )gitnexus (mcp|analyze|serve|wiki)|ladybug' || true
	else
		# shellcheck disable=SC2009
		ps aux 2>/dev/null | grep -Ei '(/| )gitnexus (mcp|analyze|serve|wiki)|ladybug' | grep -v grep || true
	fi
}

# --- Per-index safety (ported from Dotfiles v1.0.73 ecac3ed) ----------------
# Native analyze has an index-directory writer lock; it is not a reader lock.
# The explicit conditional refresh uses staged full rebuild on Linux (see policy).
# Preflight remains conservative for current readers and ambiguous evidence.
# Evidence is exact (file holders incl. mmap via lsof, known analyze/wiki
# writers for THIS repo). Unrelated idle MCP servers do not block. Anything
# unverifiable fails closed. Never prints raw argv, never signals processes.
# Test seams: GNX_PROC_ROOT, GNX_LSOF_BIN.

_gnx_proc_root() { printf '%s\n' "${GNX_PROC_ROOT:-/proc}"; }

_gnx_proc_name() {
	local pr
	pr="$(_gnx_proc_root)"
	sed -n 's/^Name:[[:space:]]*//p' "${pr}/$1/status" 2>/dev/null | head -n 1
}

_gnx_proc_ppid() {
	local pr
	pr="$(_gnx_proc_root)"
	sed -n 's/^PPid:[[:space:]]*//p' "${pr}/$1/status" 2>/dev/null | head -n 1
}

# Prints the first ancestor name that looks like a known agent, else "unknown".
_gnx_infer_agent_parent() {
	local pid="$1" hops=0 name
	while [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 && "$hops" -lt 8 ]]; do
		name="$(_gnx_proc_name "$pid")"
		case "$name" in
		codex* | claude* | cursor* | opencode*)
			printf '%s\n' "$name"
			return 0
			;;
		esac
		pid="$(_gnx_proc_ppid "$pid")"
		hops=$((hops + 1))
	done
	printf 'unknown\n'
}

# Classify a pid from its argv without printing it: mcp|analyze|wiki|serve|other|unreadable
_gnx_proc_kind() {
	local pr kind="other" a seen=0
	pr="$(_gnx_proc_root)"
	[[ -r "${pr}/$1/cmdline" ]] || {
		printf 'unreadable\n'
		return 0
	}
	while IFS= read -r -d '' a; do
		if [[ "$seen" == 1 ]]; then
			case "$a" in
			mcp | analyze | wiki | serve)
				kind="$a"
				break
				;;
			esac
			seen=0
		fi
		[[ "${a##*/}" == gitnexus || "$a" == */gitnexus/dist/cli/index.js ]] && seen=1
	done <"${pr}/$1/cmdline"
	printf '%s\n' "$kind"
}

# analyze/wiki target path (first positional arg after the subcommand, else cwd).
# Empty output when cwd is unreadable.
_gnx_proc_target() {
	local pr a seen=0 target="" cwd
	pr="$(_gnx_proc_root)"
	while IFS= read -r -d '' a; do
		if [[ "$seen" == 2 ]]; then
			case "$a" in
			--skip-agents-md | --skip-skills | --index-only | --force | -f | --watch | --no-stats | --no-parse-cache | --skip-fts | --pdg) ;;
			-*) return 0 ;; # Unknown option may consume a value; target is unverified.
			*)
				target="$a"
				break
				;;
			esac
			continue
		elif [[ "$seen" == 1 ]]; then
			seen=2
			continue
		fi
		[[ "${a##*/}" == gitnexus || "$a" == */gitnexus/dist/cli/index.js ]] && seen=1
	done <"${pr}/$1/cmdline"
	cwd="$(readlink "${pr}/$1/cwd" 2>/dev/null)" || return 0
	if [[ -z "$target" ]]; then
		printf '%s\n' "$cwd"
	elif [[ "$target" == /* ]]; then
		printf '%s\n' "$target"
	else
		printf '%s/%s\n' "$cwd" "$target"
	fi
}

# Sets GNX_INDEX_STATE=free|busy|unknown and GNX_INDEX_REASONS (array, no argv).
gitnexus_index_inspect() {
	local repo_root lbug pr lsof_bin lsof_out="" lsof_err rc=0 pid kind target self_pids f d
	GNX_INDEX_STATE="free"
	GNX_INDEX_REASONS=()
	repo_root="$(readlink -f -- "$1" 2>/dev/null || printf '%s' "$1")"
	lbug="${repo_root}/.gitnexus/lbug"
	pr="$(_gnx_proc_root)"
	lsof_bin="${GNX_LSOF_BIN:-lsof}"
	self_pids=" $$ ${BASHPID:-$$} "

	# 1. Exact holders of the DB family (device+inode, incl. mmap) via lsof.
	local -a files=()
	for f in "$lbug" "${lbug}.wal" "${lbug}.shadow" "${lbug}.lock" "${lbug}.wal.checkpoint" "${lbug}.staging."*; do
		[[ -e "$f" ]] && files+=("$f")
	done
	if ((${#files[@]} > 0)); then
		if ! command -v "$lsof_bin" >/dev/null 2>&1; then
			GNX_INDEX_STATE="unknown"
			GNX_INDEX_REASONS+=("cannot inspect index file holders: lsof unavailable")
		else
			lsof_err="$(mktemp)" || {
				GNX_INDEX_STATE="unknown"
				GNX_INDEX_REASONS+=("cannot create temporary inspection evidence")
				return 0
			}
			lsof_out="$("$lsof_bin" -F p -- "${files[@]}" 2>"$lsof_err")" || rc=$?
			if [[ "$rc" -gt 1 || -s "$lsof_err" ]]; then
				GNX_INDEX_STATE="unknown"
				GNX_INDEX_REASONS+=("cannot inspect index file holders: lsof incomplete or failed (exit ${rc})")
			else
				while IFS= read -r pid; do
					[[ "$pid" == p* ]] || continue
					pid="${pid#p}"
					GNX_INDEX_STATE="busy"
					GNX_INDEX_REASONS+=("index holder pid=${pid} name=$(_gnx_proc_name "$pid") kind=$(_gnx_proc_kind "$pid") agent-parent=$(_gnx_infer_agent_parent "$pid") (inferred)")
				done <<<"$lsof_out"
			fi
			rm -f -- "$lsof_err"
		fi
	fi

	# 2. Known analyze/wiki writers scoped to this repo (cwd is not MCP scope).
	if [[ ! -r "$pr" || ! -x "$pr" || ! -d "$pr" ]]; then
		[[ "$GNX_INDEX_STATE" == free ]] && GNX_INDEX_STATE="unknown"
		GNX_INDEX_REASONS+=("process inspection unavailable")
		return 0
	fi
	for d in "${pr}"/[0-9]*; do
		[[ -d "$d" ]] || continue
		pid="${d##*/}"
		[[ "$self_pids" == *" $pid "* ]] && continue
		kind="$(_gnx_proc_kind "$pid")"
		case "$kind" in
		analyze | wiki)
			target="$(_gnx_proc_target "$pid")"
			if [[ -z "$target" ]]; then
				[[ "$GNX_INDEX_STATE" == free ]] && GNX_INDEX_STATE="unknown"
				GNX_INDEX_REASONS+=("gitnexus ${kind} pid=${pid}: target repo unverifiable")
			else
				target="$(readlink -f -- "$target" 2>/dev/null || printf '%s' "$target")"
				if [[ "$target" == "$repo_root" || "$target" == "$repo_root"/* ]]; then
					GNX_INDEX_STATE="busy"
					GNX_INDEX_REASONS+=("gitnexus ${kind} writer pid=${pid} targets this repo agent-parent=$(_gnx_infer_agent_parent "$pid") (inferred)")
				fi
			fi
			;;
		mcp | serve)
			GNX_INDEX_REASONS+=("gitnexus ${kind} pid=${pid} agent-parent=$(_gnx_infer_agent_parent "$pid") (inferred); no holder inferred from cwd")
			;;
		esac
	done
	if [[ "$GNX_INDEX_STATE" == free ]]; then
		GNX_INDEX_REASONS+=("no exact holder or repo-scoped writer; unrelated MCP/serve processes ignored")
	fi
	return 0
}

# Returns 0 (blocked) when busy OR unknown; 1 only when exact evidence says free.
# Snapshot only: readers can attach after inspection. Explicit conditional refresh
# uses a staged rebuild; native locking remains authoritative for writers. No signals.
gitnexus_index_in_use() {
	gitnexus_index_inspect "$1"
	[[ "$GNX_INDEX_STATE" != free ]]
}

# Recovery sidecars that indicate an interrupted or concurrent native write.
# Their presence without a holder is a stale-lock candidate: never removed here.
GNX_INDEX_SIDECARS=(lbug.wal lbug.shadow lbug.wal.checkpoint lbug.lock)

# Sets GNX_PREFLIGHT=ok|busy|unknown|sidecar plus GNX_INDEX_STATE/REASONS and
# GNX_PREFLIGHT_SIDECARS. Read-only: never deletes, never signals.
gitnexus_refresh_preflight() {
	local repo_root sidecar
	repo_root="$(readlink -f -- "$1" 2>/dev/null || printf '%s' "$1")"
	GNX_PREFLIGHT_SIDECARS=()
	gitnexus_index_inspect "$repo_root"
	case "$GNX_INDEX_STATE" in
	busy) GNX_PREFLIGHT="busy" ;;
	unknown) GNX_PREFLIGHT="unknown" ;;
	*) GNX_PREFLIGHT="ok" ;;
	esac
	for sidecar in "${GNX_INDEX_SIDECARS[@]}"; do
		[[ -e "${repo_root}/.gitnexus/${sidecar}" ]] && GNX_PREFLIGHT_SIDECARS+=("$sidecar")
	done
	if [[ "$GNX_PREFLIGHT" == ok && ${#GNX_PREFLIGHT_SIDECARS[@]} -gt 0 ]]; then
		GNX_PREFLIGHT="sidecar"
	fi
	return 0
}

# Machine-readable preflight for DevXKit Python callers (one key=value per line).
gitnexus_refresh_preflight_print() {
	local item
	gitnexus_refresh_preflight "$1"
	printf 'preflight=%s\n' "$GNX_PREFLIGHT"
	printf 'index_state=%s\n' "$GNX_INDEX_STATE"
	for item in "${GNX_PREFLIGHT_SIDECARS[@]}"; do
		printf 'sidecar=%s\n' "$item"
	done
	for item in "${GNX_INDEX_REASONS[@]}"; do
		printf 'reason=%s\n' "${item//$'\n'/ }"
	done
}

# shellcheck disable=SC2120
gitnexus_serve() {
	_gnx_with_managed_node serve "$@"
}

gitnexus_analyze_here() {
	local repo_root
	repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
		echo "ERROR: gnx-analyze-here debe ejecutarse dentro de un repositorio Git." >&2
		return 1
	}

	# Optional leading "--" (e.g. gnx-analyze-here -- --skip-agents-md) must not reach
	# gitnexus analyze, or GitNexus treats "--" as the repo path.
	if [[ "${1:-}" == "--" ]]; then
		shift
	fi

	local analyze_args=(.)
	if (($# > 0)); then
		analyze_args+=("$@")
	fi
	if _gnx_apply_dotfiles_analyze_policy "$repo_root" "${analyze_args[@]}"; then
		analyze_args+=("--skip-skills")
	fi

	if [[ -z "${DEVXKIT_GITNEXUS_ANALYZE_QUIET:-}" ]]; then
		echo "Analizando repositorio actual con GitNexus..."
	fi
	(
		cd "$repo_root" || exit 1
		_gnx_analyze_with_managed_node "${analyze_args[@]}"
	)
}

gitnexus_wiki_here() {
	local repo_root api_key="" wiki_output
	repo_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
		echo "No estas en un repositorio Git" >&2
		return 1
	}

	if [[ -n "${OPENAI_API_KEY:-}" ]]; then
		api_key="$OPENAI_API_KEY"
	elif [[ -n "${GITNEXUS_API_KEY:-}" ]]; then
		api_key="$GITNEXUS_API_KEY"
	fi

	if [[ -z "$api_key" ]]; then
		echo "No se encontro API key de OpenAI" >&2
		echo "Configura OPENAI_API_KEY o GITNEXUS_API_KEY" >&2
		return 1
	fi

	wiki_output="$repo_root/docs/wiki"
	mkdir -p "$wiki_output"

	(
		cd "$repo_root" || exit 1
		local analyze_args=(.)
		if _gnx_apply_dotfiles_analyze_policy "$repo_root" "${analyze_args[@]}"; then
			analyze_args+=("--skip-skills")
		fi
		if ! _gnx_with_managed_node status >/dev/null 2>&1; then
			echo "Indexando repositorio..."
			_gnx_analyze_with_managed_node "${analyze_args[@]}" || exit $?
		fi
		echo "Generando wiki en $wiki_output..."
		_gnx_with_managed_node wiki "$wiki_output" --api-key "$api_key"
	)
}

gitnexus_map() {
	gitnexus_analyze_here "$@" || return $?
	echo ""
	echo "Iniciando servidor GitNexus..."
	echo "Presiona Ctrl+C para detener"
	# shellcheck disable=SC2119
	gitnexus_serve
}
