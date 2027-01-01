#!/usr/bin/env bash
# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# Shared service-location helpers for macOS/Linux. Source from the other scripts:
#   . "$SCRIPT_DIR/_service-common.sh"
#
# Counterpart to _service-common.ps1 (Windows). Same reason for existing: the
# interpreter the service runs is NOT derivable from the repo layout. A release
# install points the unit at a PyPI-backed venv under whatever --service-root said
# at install time, so scripts that assume "$REPO_ROOT/.venv" gate the wrong
# environment entirely.
#
# The rendered launchd plist / systemd unit is the source of truth, so ask it.

# The installer-owned POSIX name decision: the installed unit anchors it, because the CLI bin
# directory already uses `$XDG_DATA_HOME/evermatter` and macOS application support is case-insensitive.
# A shell mirror of evermatter.install_names.posix_name, kept in step by tests/test_install_names.py.
_evermatter_unit_file_for_name() {
    local name="$1"
    case "$(uname -s)" in
        Darwin) printf '%s/Library/LaunchAgents/com.%s.plist\n' "$HOME" "$name" ;;
        Linux)  printf '%s/systemd/user/%s.service\n' "${XDG_CONFIG_HOME:-$HOME/.config}" "$name" ;;
        *)      return 1 ;;
    esac
}

_evermatter_config_root_for_name() {
    local name="$1"
    local capitalized
    case "$name" in
        exomem) capitalized="Exomem" ;;
        evermatter) capitalized="Evermatter" ;;
        *) return 1 ;;
    esac
    case "$(uname -s)" in
        Darwin) printf '%s/Library/Application Support/%s\n' "$HOME" "$capitalized" ;;
        Linux)  printf '%s/%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}" "$name" ;;
        *)      return 1 ;;
    esac
}

_evermatter_default_service_root_for_name() {
    local name="$1"
    case "$(uname -s)" in
        Darwin) printf '%s/service\n' "$(_evermatter_config_root_for_name "$name")" ;;
        Linux)  printf '%s/%s/service\n' "${XDG_DATA_HOME:-$HOME/.local/share}" "$name" ;;
        *)      return 1 ;;
    esac
}

_evermatter_unlinked_install_path() {
    local path="$1"
    [[ ( -e "$path" || -L "$path" ) && ! -L "$path" && ! -L "${path%/*}" ]]
}

evermatter_installer_name() {
    local new_unit old_unit old_config old_service_root
    new_unit="$(_evermatter_unit_file_for_name evermatter)" || return 1
    old_unit="$(_evermatter_unit_file_for_name exomem)" || return 1
    old_config="$(_evermatter_config_root_for_name exomem)" || return 1
    old_service_root="$(_evermatter_default_service_root_for_name exomem)" || return 1
    if [[ -e "$new_unit" || -L "$new_unit" ]]; then
        printf 'evermatter\n'
    elif [[ -e "$old_unit" || -L "$old_unit" ]] \
        || _evermatter_unlinked_install_path "$old_config/service.env" \
        || _evermatter_unlinked_install_path "$old_service_root"; then
        printf 'exomem\n'
    else
        printf 'evermatter\n'
    fi
}

evermatter_config_root() {
    _evermatter_config_root_for_name "$(evermatter_installer_name)"
}

evermatter_default_service_root() {
    _evermatter_default_service_root_for_name "$(evermatter_installer_name)"
}

evermatter_label() { printf 'com.%s\n' "$(evermatter_installer_name)"; }
evermatter_service_name() { evermatter_installer_name; }

EXOMEM_SERVICE_COMMON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXOMEM_TRANSITION_RECEIPT_TOOL="$EXOMEM_SERVICE_COMMON_DIR/service-transition-receipt.py"
EXOMEM_MANAGED_STOP_TOOL="$EXOMEM_SERVICE_COMMON_DIR/../src/evermatter/managed_stop.py"
EXOMEM_SERVICE_STATE_BINDING_TOOL="$EXOMEM_SERVICE_COMMON_DIR/../src/evermatter/service_state_binding.py"
EXOMEM_INSTALL_INFO_TOOL="$EXOMEM_SERVICE_COMMON_DIR/../src/evermatter/install_info.py"
EXOMEM_SERVICE_PYTHON_TOOL="$EXOMEM_SERVICE_COMMON_DIR/../src/evermatter/service_python.py"

evermatter_lock_managed_operator() {
    evermatter_lock_file "$1/operator.lock" "$2"
}

evermatter_lock_file() {
    local path="$1" old_mask
    local -n lock_descriptor="$2"
    old_mask="$(umask)"
    umask 077
    if [[ -L "$path" ]] || ! exec {lock_descriptor}<>"$path"; then
        umask "$old_mask"
        return 1
    fi
    umask "$old_mask"
    flock -xn "$lock_descriptor"
}

# Setting names. The package (env_compat) holds this rule; the shell readers keep
# this one copy, and tests/test_setting_names_in_step.py keeps it in step. A setting
# `EVERMATTER_X` may also be named `EXOMEM_X` or the pre-rename `KB_MCP_X`; read
# `EVERMATTER_X`, else `EXOMEM_X`, else `KB_MCP_X`. A placement setting (it picks
# the vault or a state root) that a source names both `EVERMATTER_X` and `EXOMEM_X`
# with different values is refused: a guess runs on the wrong data. The message
# names both variables, never the values. Any other conflict lets `EVERMATTER_X` win.
#
# evermatter_resolve_setting LOOKUP SOURCE EVERMATTER_X [LOOKUP_ARGS...] prints the value.
# LOOKUP LITERAL_NAME [LOOKUP_ARGS...] prints that one name's value and returns 1
# when the source does not set it, so a set but empty name still counts as set.
evermatter_resolve_setting() {
    local lookup="$1" source="$2" name="$3" suffix
    local canonical="" previous="" legacy=""
    local has_canonical=1 has_previous=1 has_legacy=1
    shift 3
    if [[ "$name" != EVERMATTER_* ]]; then
        "$lookup" "$name" "$@" || true
        return 0
    fi
    suffix="${name#EVERMATTER_}"
    if canonical="$("$lookup" "EVERMATTER_$suffix" "$@")"; then has_canonical=0; fi
    if previous="$("$lookup" "EXOMEM_$suffix" "$@")"; then has_previous=0; fi
    if legacy="$("$lookup" "KB_MCP_$suffix" "$@")"; then has_legacy=0; fi
    if (( has_canonical == 0 )); then
        if (( has_previous == 0 )) && [[ "$previous" != "$canonical" ]]; then
            # The closed set of settings that choose where data lives, defined by the package itself.
            case "$suffix" in
                VAULT_PATH|STATE_ROOT|HOSTED_STATE_ROOT)
                    echo "EXOMEM_$suffix and EVERMATTER_$suffix are set to different values in $source, so it is unclear which to use. Set each value once, under its EVERMATTER_ name, and remove or unset the other name, then run it again." >&2
                    return 2
                    ;;
            esac
        fi
        printf '%s' "$canonical"
    elif (( has_previous == 0 )); then
        printf '%s' "$previous"
    elif (( has_legacy == 0 )); then
        printf '%s' "$legacy"
    fi
    return 0
}

# One literal name out of the process environment, for evermatter_resolve_setting.
evermatter_process_env_lookup() {
    local literal="$1"
    [[ -n "${!literal+x}" ]] || return 1
    printf '%s' "${!literal}"
}

# Read EVERMATTER_X out of the process environment under any of its names.
evermatter_process_setting() {
    evermatter_resolve_setting evermatter_process_env_lookup "the process environment" "$1"
}

# Force EVERMATTER_X to a value for every process this shell starts: set it and remove the
# EXOMEM_X and KB_MCP_X spellings from the process environment. A child that
# inherited both names with different values would refuse to start (the package rule
# above), so a forced value that left an inherited alias in place would stop it.
evermatter_export_setting() {
    local name="$1" value="$2"
    [[ "$name" == EVERMATTER_?* ]] || { echo "evermatter_export_setting takes an EVERMATTER_ name, not $name" >&2; return 2; }
    unset "EXOMEM_${name#EVERMATTER_}" "KB_MCP_${name#EVERMATTER_}"
    export "$name=$value"
}

evermatter_transition_receipt_path() {
    local service_id="$1" root
    [[ "$service_id" =~ ^[A-Za-z0-9_.@-]+$ ]] || return 2
    if [[ -n "${EVERMATTER_TRANSITION_RECEIPT_ROOT:-}" ]]; then
        root="$EVERMATTER_TRANSITION_RECEIPT_ROOT"
    elif [[ "$(uname -s)" == "Darwin" ]]; then
        root="$(evermatter_config_root)/transitions"
    else
        root="$(evermatter_state_home)/transitions"
    fi
    [[ "$root" == /* ]] || return 2
    printf '%s/%s.json\n' "$root" "$service_id"
}

evermatter_launcher_receipt_path() {
    "$1" "$EXOMEM_TRANSITION_RECEIPT_TOOL" launcher-path --runtime "$2"
}

evermatter_assert_no_launcher_recovery() {
    local path
    path="$(evermatter_launcher_receipt_path "$1" "$2")" || return 1
    [[ ! -e "$path" && ! -L "$path" ]]
}

evermatter_create_transition_receipt() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5"
    local vault="$6" port="$7" target_port="$8" worker_pid="$9" listener_pids="${10:-}" stop_attempt="${11:-}"
    local captured_boot="${12:-}"
    local args=(
        create --path "$receipt" --service-id "$service_id"
        --binding-path "$binding" --state-root "$state_root" --vault "$vault"
        --target-port "$target_port" --port "$port" --worker-pid "$worker_pid"
    ) pid
    while IFS= read -r pid; do
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] && args+=(--listener-pid "$pid")
    done <<< "$listener_pids"
    [[ -z "$stop_attempt" ]] || args+=(--stop-attempt "$stop_attempt")
    [[ -z "$captured_boot" ]] || args+=(--captured-boot "$captured_boot")
    "$python" "$EXOMEM_TRANSITION_RECEIPT_TOOL" "${args[@]}"
}

evermatter_verify_transition_receipt() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5" vault="$6" target_port="$7"
    "$python" "$EXOMEM_TRANSITION_RECEIPT_TOOL" verify \
        --path "$receipt" --service-id "$service_id" \
        --binding-path "$binding" --state-root "$state_root" --vault "$vault" \
        --target-port "$target_port" --json
}

evermatter_transition_receipt_field() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5" vault="$6" target_port="$7" field="$8"
    "$python" "$EXOMEM_TRANSITION_RECEIPT_TOOL" verify \
        --path "$receipt" --service-id "$service_id" \
        --binding-path "$binding" --state-root "$state_root" --vault "$vault" \
        --target-port "$target_port" --field "$field"
}

evermatter_update_transition_receipt() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5"
    local vault="$6" target_port="$7" phase="$8" observed_pids="${9:-}" pid
    local args=(
        phase --path "$receipt" --service-id "$service_id"
        --binding-path "$binding" --state-root "$state_root" --vault "$vault"
        --target-port "$target_port" --phase "$phase"
    )
    while IFS= read -r pid; do
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] && args+=(--observed-pid "$pid")
    done <<< "$observed_pids"
    "$python" "$EXOMEM_TRANSITION_RECEIPT_TOOL" "${args[@]}"
}

evermatter_publish_failed_transition_receipt() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5"
    local vault="$6" target_port="$7" observed_worker_pid="${8:-0}"
    local phase receipt_port ports port listeners listener_pid proof_pids="" published_pids

    phase="$(evermatter_transition_receipt_field \
        "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" phase)" \
        || return 1
    if [[ "$observed_worker_pid" =~ ^[1-9][0-9]*$ ]]; then
        proof_pids="$observed_worker_pid"
    fi
    if [[ "$phase" == "starting" || "$phase" == "started" ]]; then
        receipt_port="$(evermatter_transition_receipt_field \
            "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" port)" \
            || return 1
        ports="$(printf '%s\n%s\n' "$receipt_port" "$target_port" | awk '!seen[$0]++')"
        while IFS= read -r port; do
            [[ "$port" =~ ^[1-9][0-9]*$ ]] || {
                echo "transition receipt contains an invalid listener port; failed-start proof was not published." >&2
                return 1
            }
            if ! listeners="$(evermatter_listener_pids "$port")"; then
                echo "cannot capture a trustworthy failed-start listener pid set for port $port." >&2
                return 1
            fi
            while IFS= read -r listener_pid; do
                [[ -z "$listener_pid" ]] && continue
                [[ "$listener_pid" =~ ^[1-9][0-9]*$ ]] || {
                    echo "listener enumeration for port $port returned an unattributable process." >&2
                    return 1
                }
                proof_pids="${proof_pids:+$proof_pids$'\n'}$listener_pid"
            done <<< "$listeners"
        done <<< "$ports"
    fi
    proof_pids="$(printf '%s\n' "$proof_pids" | awk '/^[1-9][0-9]*$/ && !seen[$0]++')"
    if [[ "$phase" == "starting" || "$phase" == "started" ]]; then
        evermatter_update_transition_receipt \
            "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" \
            "$target_port" "$phase" "$proof_pids" || return 1
        published_pids="$(evermatter_transition_receipt_field \
            "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" \
            "$target_port" proof_pids)" || return 1
        while IFS= read -r listener_pid; do
            [[ -z "$listener_pid" ]] && continue
            grep -Fxq -- "$listener_pid" <<< "$published_pids" || {
                echo "durable failed-start process proof is incomplete; receipt remains non-resumable." >&2
                return 1
            }
        done <<< "$proof_pids"
        evermatter_update_transition_receipt \
            "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" \
            "$target_port" failed ""
        return
    fi
    evermatter_update_transition_receipt \
        "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" \
        "$target_port" failed "$proof_pids"
}

evermatter_clear_transition_receipt() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5" vault="$6" target_port="$7"
    "$python" "$EXOMEM_TRANSITION_RECEIPT_TOOL" clear \
        --path "$receipt" --service-id "$service_id" \
        --binding-path "$binding" --state-root "$state_root" --vault "$vault" \
        --target-port "$target_port"
}

evermatter_unit_file() {
    case "$(uname -s)" in
        Darwin) echo "$HOME/Library/LaunchAgents/$(evermatter_label).plist" ;;
        Linux)  echo "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$(evermatter_service_name).service" ;;
        *)      return 1 ;;
    esac
}

# Print the service-manager identity declared by a rendered unit. A selected
# suffixed unit must never be controlled through the default exomem identity.
evermatter_service_id() {
    local unit="${1:-}" value=""
    [[ -n "$unit" && -f "$unit" ]] || return 1
    case "$(uname -s)" in
        Darwin)
            if [[ -x /usr/libexec/PlistBuddy ]]; then
                value="$(/usr/libexec/PlistBuddy -c 'Print :Label' "$unit" 2>/dev/null || true)"
            elif command -v plutil >/dev/null 2>&1; then
                value="$(plutil -extract Label raw -o - "$unit" 2>/dev/null || true)"
            fi
            ;;
        Linux)
            value="$(basename "$unit")"
            value="${value%.service}"
            ;;
        *) return 1 ;;
    esac
    [[ "$value" =~ ^[A-Za-z0-9_.@-]+$ ]] || return 1
    printf '%s\n' "$value"
}

# Print the interpreter the installed service launches, or nothing.
evermatter_service_python() {
    local unit="${1:-}"
    [[ -n "$unit" ]] || unit="$(evermatter_unit_file)" || return 1
    [[ -f "$unit" ]] || return 1
    if [[ "$(uname -s)" == "Darwin" ]]; then
        # First ProgramArguments entry is the interpreter.
        grep -o '<string>[^<]*/bin/python</string>' "$unit" \
            | head -n1 | sed 's|<string>||; s|</string>||'
    else
        sed -n 's|^ExecStart="\([^"]*\)".*|\1|p' "$unit" | head -n1
    fi
}

evermatter_service_is_managed() {
    local unit="${1:-}"
    # Both names: a unit from before the rename says exomem; the D5 removal review drops it.
    [[ -f "$unit" ]] && grep -Eq '^ExecStart=.* -m (evermatter|exomem)\.service_manager serve([[:space:]]|$)' "$unit"
}

evermatter_managed_runtime_dir() {
    local unit="$1" python="$2"
    "$python" - "$unit" <<'PY'
import shlex
import sys
from pathlib import Path

for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    if line.startswith("ExecStart="):
        args = shlex.split(line.partition("=")[2])
        start = 2 if args[1:2] == ["-I"] else 1
        # Both names: a unit from before the rename says exomem; the D5 removal review drops it.
        if args[start:start + 3] in (["-m", "evermatter.service_manager", "serve"], ["-m", "exomem.service_manager", "serve"]):
            print(args[args.index("--runtime-dir") + 1])
            break
PY
}

# Print the port the service was installed with; defaults to 8765.
evermatter_service_port() {
    local unit="${1:-}" port
    [[ -n "$unit" ]] || unit="$(evermatter_unit_file)" || { echo 8765; return; }
    if [[ ! -f "$unit" ]]; then echo 8765; return; fi
    if [[ "$(uname -s)" == "Darwin" ]]; then
        port="$(grep -A1 '<string>--port</string>' "$unit" \
            | grep -o '<string>[0-9]*</string>' | head -n1 | tr -cd '0-9')"
    else
        port="$(sed -n 's|.*--port \([0-9]*\).*|\1|p' "$unit" | head -n1)"
    fi
    echo "${port:-8765}"
}

# Print the exact managed worker pid. Zero means no observable worker.
evermatter_service_worker_pid() {
    local service_id="${1:-}" value=""
    case "$(uname -s)" in
        Darwin)
            [[ -n "$service_id" ]] || service_id="$(evermatter_label)"
            value="$(launchctl print "gui/$(id -u)/$service_id" 2>/dev/null \
                | sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -n1)"
            ;;
        Linux)
            [[ -n "$service_id" ]] || service_id="$(evermatter_service_name)"
            value="$(systemctl --user show "$service_id" \
                --property MainPID --value 2>/dev/null || true)"
            ;;
    esac
    [[ "$value" =~ ^[1-9][0-9]*$ ]] && printf '%s\n' "$value" || printf '0\n'
}

evermatter_pid_alive() {
    local pid="$1" observed
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    observed="$(ps -p "$pid" -o pid= 2>/dev/null | tr -d '[:space:]')"
    [[ "$observed" == "$pid" ]]
}

evermatter_service_is_stopped() {
    local service_id="${1:-}"
    case "$(uname -s)" in
        Darwin)
            [[ -n "$service_id" ]] || service_id="$(evermatter_label)"
            ! launchctl print "gui/$(id -u)/$service_id" >/dev/null 2>&1
            ;;
        Linux)
            local state
            [[ -n "$service_id" ]] || service_id="$(evermatter_service_name)"
            state="$(systemctl --user show "$service_id" \
                --property ActiveState --value 2>/dev/null || true)"
            [[ "$state" == "inactive" || "$state" == "failed" ]]
            ;;
        *) return 1 ;;
    esac
}

# Print unique pids listening on a port. Return 2 when no trustworthy probe is
# available; an empty successful result means the port is proven unbound.
evermatter_listener_pids() {
    local port="$1" output status pids="" line line_pids
    if command -v lsof >/dev/null 2>&1; then
        set +e
        output="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>&1)"
        status=$?
        set -e
        if [[ "$status" -gt 1 ]]; then return 2; fi
        if [[ "$status" -eq 1 ]]; then
            [[ -z "$output" ]] || return 2
            return 0
        fi
        while IFS= read -r line; do
            [[ -z "$line" ]] && continue
            [[ "$line" =~ ^[1-9][0-9]*$ ]] || return 2
        done <<< "$output"
        printf '%s\n' "$output" | awk '!seen[$0]++'
        return 0
    fi
    if command -v ss >/dev/null 2>&1; then
        output="$(ss -H -ltnp "sport = :$port" 2>/dev/null)" || return 2
        [[ -z "$output" ]] && return 0
        while IFS= read -r line; do
            line_pids="$(printf '%s\n' "$line" \
                | grep -o 'pid=[0-9][0-9]*' \
                | cut -d= -f2 \
                | awk '!seen[$0]++')" || true
            # `ss` can mix attributable sockets with sockets owned by another
            # security context. Every visible row needs a pid; a partial set is
            # ambiguous and cannot authorize cleanup or migration.
            [[ -n "$line_pids" ]] || return 2
            pids="${pids:+$pids$'\n'}$line_pids"
        done <<< "$output"
        [[ -n "$pids" ]] || return 2
        printf '%s\n' "$pids" | awk '!seen[$0]++'
        return 0
    fi
    return 2
}

evermatter_assert_listener_unbound() {
    local port="$1" listeners
    if ! listeners="$(evermatter_listener_pids "$port")"; then
        echo "cannot prove listener port $port is unbound; neither lsof nor ss produced a trustworthy result." >&2
        return 1
    fi
    if [[ -n "$listeners" ]]; then
        echo "listener port $port is still owned by pid(s): $(printf '%s' "$listeners" | tr '\n' ' ')." >&2
        return 1
    fi
}

evermatter_assert_listener_owned_by_worker() {
    local port="$1" worker_pid="$2" deadline=$((SECONDS + ${3:-60})) listeners
    while (( SECONDS < deadline )); do
        listeners="$(evermatter_listener_pids "$port")" || {
            echo "cannot prove listener port $port belongs to worker $worker_pid." >&2
            return 1
        }
        if [[ "$listeners" == "$worker_pid" ]]; then return 0; fi
        if [[ -n "$listeners" ]]; then
            echo "listener port $port is not owned only by selected worker $worker_pid (observed: $listeners)." >&2
            return 1
        fi
        sleep 1
    done
    echo "selected worker $worker_pid never bound listener port $port." >&2
    return 1
}

evermatter_stop_service() {
    local service_id="${1:-}"
    case "$(uname -s)" in
        Darwin)
            [[ -n "$service_id" ]] || service_id="$(evermatter_label)"
            launchctl bootout "gui/$(id -u)/$service_id" >/dev/null 2>&1
            ;;
        Linux)
            [[ -n "$service_id" ]] || service_id="$(evermatter_service_name)"
            systemctl --user stop "$service_id"
            ;;
        *) return 1 ;;
    esac
}

evermatter_start_service() {
    local unit_file="$1" service_id="${2:-}"
    case "$(uname -s)" in
        Darwin)
            [[ -n "$service_id" ]] || service_id="$(evermatter_label)"
            launchctl bootstrap "gui/$(id -u)" "$unit_file"
            launchctl kickstart "gui/$(id -u)/$service_id"
            ;;
        Linux)
            [[ -n "$service_id" ]] || service_id="$(evermatter_service_name)"
            systemctl --user daemon-reload
            systemctl --user start "$service_id"
            ;;
        *) return 1 ;;
    esac
}

evermatter_assert_service_stopped() {
    local captured_pids="$1" ports="$2" service_id="${3:-}" pid port
    evermatter_service_is_stopped "$service_id" || {
        echo "service manager does not prove Evermatter stopped; offline migration refused." >&2
        return 1
    }
    [[ -n "$captured_pids" ]] || {
        echo "no pre-stop worker pid was captured; offline migration refused." >&2
        return 1
    }
    while IFS= read -r pid; do
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] || continue
        if evermatter_pid_alive "$pid"; then
            echo "captured Evermatter transition pid $pid is still alive; offline migration refused." >&2
            return 1
        fi
    done <<< "$captured_pids"
    while IFS= read -r port; do
        [[ "$port" =~ ^[1-9][0-9]*$ ]] || continue
        evermatter_assert_listener_unbound "$port" || return 1
    done <<< "$ports"
}

evermatter_assert_stopped_resume_authority() {
    local python="$1" receipt="$2" service_id="$3" binding="$4" state_root="$5" vault="$6" target_port="$7"
    local phase pids ports pid port
    evermatter_verify_transition_receipt \
        "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" \
        >/dev/null || {
        echo "exact durable transition receipt is missing or invalid; stopped-transition recovery refused." >&2
        return 1
    }
    phase="$(evermatter_transition_receipt_field \
        "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" phase)" \
        || return 1
    [[ "$phase" != superseded ]] || return 1
    if [[ "$phase" == "starting" || "$phase" == "started" ]]; then
        echo "transition receipt records an incomplete start with no complete process proof; recovery refused." >&2
        return 1
    fi
    evermatter_service_is_stopped "$service_id" || {
        echo "service manager does not prove Evermatter stopped; stopped-transition recovery refused." >&2
        return 1
    }
    pids="$(evermatter_transition_receipt_field \
        "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" proof_pids)" \
        || return 1
    while IFS= read -r pid; do
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] || continue
        if evermatter_pid_alive "$pid"; then
            echo "captured transition pid $pid is still alive; recovery refused." >&2
            return 1
        fi
    done <<< "$pids"
    ports="$(
        evermatter_transition_receipt_field \
            "$python" "$receipt" "$service_id" "$binding" "$state_root" "$vault" "$target_port" port
        printf '%s\n' "$target_port"
    )"
    while IFS= read -r port; do
        [[ "$port" =~ ^[1-9][0-9]*$ ]] || continue
        evermatter_assert_listener_unbound "$port" || return 1
    done <<< "$(printf '%s\n' "$ports" | awk '!seen[$0]++')"
}

evermatter_assert_service_restarted() {
    local before="${1:-0}" after="${2:-0}"
    if ! [[ "$after" =~ ^[1-9][0-9]*$ ]] || ! evermatter_pid_alive "$after"; then
        echo "no running Evermatter worker pid was observed after start." >&2
        return 1
    fi
    if [[ "$before" =~ ^[1-9][0-9]*$ && "$before" == "$after" ]]; then
        echo "Evermatter is still running the captured pre-transition pid $before." >&2
        return 1
    fi
}

evermatter_wait_worker_pid() {
    local deadline=$((SECONDS + ${1:-60})) service_id="${2:-}" pid
    while (( SECONDS < deadline )); do
        pid="$(evermatter_service_worker_pid "$service_id")"
        if [[ "$pid" =~ ^[1-9][0-9]*$ ]]; then printf '%s\n' "$pid"; return 0; fi
        sleep 1
    done
    return 1
}

# Whether following $1's own symlinks reaches the path $2 itself, not merely where
# it resolves: a realpath comparison cannot tell a forward link at the old path from
# a reverse link at the new one when both end at the same data; this literal walk can.
# A hop cap stands in for the cycle set the Python mirror keeps. Bash 3.2-safe.
_evermatter_links_through() {
    local current="$1" waypoint="$2" target hops=0
    while [[ -L "$current" && $hops -lt 40 ]]; do
        target="$(readlink "$current")" || return 1
        [[ "$target" == /* ]] || target="$(dirname "$current")/$target"
        [[ "$target" == "$waypoint" ]] && return 0
        current="$target"
        hops=$((hops + 1))
    done
    return 1
}

# The state home under the machine's one product name: `evermatter` when that
# state home is a real directory or the `exomem` one links to it while it does
# not itself link back (the link `--undo` leaves); else `exomem` when the `exomem`
# state home or another old location exists; else `evermatter`.
# A shell mirror of evermatter.machine_paths.name_for, kept in step by tests/test_state_move.py.
evermatter_state_home() {
    local base="${XDG_STATE_HOME:-$HOME/.local/state}" old_location
    # Python's Path drops a trailing slash; the link-chain comparison below must see the same spelling.
    while [[ "$base" == */ && "$base" != / ]]; do base="${base%/}"; done
    local -a old_locations=("$HOME/.exomem/config.json")
    if [[ "$(uname -s)" == "Darwin" && -z "${XDG_STATE_HOME:-}" ]]; then
        old_locations+=("$HOME/Library/Application Support/exomem/local-imports"
            "$HOME/Library/Application Support/exomem/cloud-imports")
    fi
    if [[ -d "$base/evermatter" && ! -L "$base/evermatter" ]] || {
        [[ -L "$base/exomem" && -d "$base/evermatter" ]] &&
            [[ "$(cd -P "$base/exomem" && pwd -P)" == "$(cd -P "$base/evermatter" && pwd -P)" ]] &&
            ! _evermatter_links_through "$base/evermatter" "$base/exomem"
    }; then
        printf '%s/evermatter\n' "$base"
        return
    fi
    for old_location in "$base/exomem" "${old_locations[@]}"; do
        if [[ -e "$old_location" || -L "$old_location" ]]; then
            printf '%s/exomem\n' "$base"
            return
        fi
    done
    printf '%s/evermatter\n' "$base"
}

evermatter_platform_state_root() {
    printf '%s/state\n' "$(evermatter_state_home)"
}

# Return and, when absent, persist the exact state root consumed by both the
# target interpreter and its managed service. The helper prints only that path;
# it never renders the rest of the service environment. The reader and writer
# live in the package (service_state_binding.py), which `evermatter move-state`
# shares; the service's interpreter runs that file as its stdin program.
evermatter_bind_service_state_root() {
    local unit_file="$1" python="$2" preferred="${3:-}" mode="${4:-bind}"
    "$python" - "$unit_file" "$(uname -s)" "$preferred" "$mode" <"$EXOMEM_SERVICE_STATE_BINDING_TOOL"
}

evermatter_select_service_state_root() {
    evermatter_bind_service_state_root "$1" "$2" "${3:-}" select
}

evermatter_service_binding_path() {
    evermatter_bind_service_state_root "$1" "$2" "" binding-path
}

# The release installs under `evermatter` or, for installs made before the
# rename, `exomem`; the probe reads whichever name the interpreter has.
# A copy of install_info.DISTRIBUTION_NAMES, temporary: openspec rename-to-evermatter task 4.2 retires it.
evermatter_installed_version() {
    local python="$1"
    shift
    [[ -x "$python" ]] || return 1
    "$python" "$@" -c "
import importlib.metadata as m
for name in ('evermatter', 'exomem'):
    try:
        print(m.version(name))
        break
    except m.PackageNotFoundError:
        continue
else:
    raise SystemExit(1)
" 2>/dev/null
}

# Pull the exomem version out of a `uv pip install` plan read on stdin, or print
# nothing. uv prints its plan as " + exomem==0.52.3" (extras normalised away), and
# prints NO "+ exomem" line when it would install nothing.
evermatter_install_plan_version() {
    sed -n 's|^[[:space:]]*+[[:space:]]*exomem==\([^[:space:]]*\)[[:space:]]*$|\1|p' | head -n1
}

# Print the concrete version an install of $2 would land in the interpreter $1, or
# return nonzero when it cannot be resolved. $3 is the currently-installed version.
#
# `--dry-run` resolves without writing, so the target can be shown to the operator
# BEFORE the install lands and the post-install assertion has something concrete to
# compare against when no --package-version was pinned. `--refresh-package exomem`
# is load-bearing: uv serves the package index out of its HTTP cache, so an unpinned
# `--upgrade` can resolve to a release that is no longer latest and exit 0 having
# done nothing -- and a target read through the same stale cache would agree with
# the stale install and vouch for it. uv writes its whole plan to stderr.
evermatter_resolve_target_version() {
    local python="$1" requirement="$2" installed="${3:-}" plan target
    plan="$(uv pip install --dry-run --upgrade --refresh-package exomem \
        --python "$python" "$requirement" 2>&1)" || return 1
    target="$(printf '%s\n' "$plan" | evermatter_install_plan_version)"
    if [[ -n "$target" ]]; then printf '%s\n' "$target"; return 0; fi
    # uv planned no change to Evermatter, so the resolved target is the installed one.
    if [[ -n "$installed" ]]; then printf '%s\n' "$installed"; return 0; fi
    return 1
}

# Fail when an install reported success without changing what is installed.
# #578: uv exited 0 having installed nothing, the script printed
# "Installed version: 0.52.2 -> 0.52.2" as a REPORT, and the deploy continued onto
# a service that restarted cleanly on the old build. before/after were already
# known; this turns the report into a gate. Args: requirement before after target.
evermatter_assert_install_applied() {
    local requirement="$1" before="${2:-}" after="${3:-}" target="${4:-}" was
    was="${before:-not installed}"
    if [[ -z "$after" ]]; then
        echo "upgrade: install of '$requirement' reported success but no Evermatter version is importable from that interpreter (was: $was). Nothing was deployed." >&2
        return 1
    fi
    if [[ -z "$target" ]]; then
        echo "upgrade: target version unresolved, so this run can only assert that SOMETHING is installed ($after). Re-run with --package-version <version> for a checked upgrade." >&2
        return 0
    fi
    if [[ "$after" != "$target" ]]; then
        echo "upgrade: install did not take: '$requirement' resolved to $target, but the interpreter still reports $after (was: $was). uv exited 0 without applying the change; re-run with --package-version $target, and check that uv is not resolving from a stale index cache." >&2
        return 1
    fi
    return 0
}

# Version declared in the repo checkout. Deliberately offline: comparing against
# the repo rather than PyPI keeps every gate usable on a disconnected box.
evermatter_repo_version() {
    local repo_root="$1"
    sed -n 's|^version *= *"\([^"]*\)".*|\1|p' "$repo_root/pyproject.toml" | head -n1
}

# One literal name out of an exact dotenv file, for evermatter_resolve_setting.
evermatter_dotenv_file_lookup() {
    local name="$1" env_file="$2"
    [[ -f "$env_file" ]] || return 1
    grep -Eq "^[[:space:]]*${name}[[:space:]]*=" "$env_file" || return 1
    # A name set twice takes its last value, as python-dotenv (the service's own reader) does.
    sed -n "s|^[[:space:]]*${name}[[:space:]]*=[[:space:]]*||p" "$env_file" \
        | tail -n1 | sed 's|^"\(.*\)"$|\1|; s|^'"'"'\(.*\)'"'"'$|\1|'
}

# Read one setting out of an exact dotenv file under any of its names, or nothing.
evermatter_dotenv_file_value() {
    local env_file="$1" name="$2"
    evermatter_resolve_setting evermatter_dotenv_file_lookup "$env_file" "$name" "$env_file"
}

# Refuse an EVERMATTER_/EXOMEM_ conflict on the hosted state root in the process environment
# or in any dotenv file named here. Call it with the vault and state-root reads, before the
# service stops or anything is published: the first process that reads the hosted state root
# refuses a conflict, and by then the service is down. Prints the resolver's message (both
# variables, no value) and returns its status.
evermatter_refuse_hosted_state_root_conflicts() {
    local dotenv_file
    for dotenv_file in "$@"; do
        evermatter_dotenv_file_value "$dotenv_file" EVERMATTER_HOSTED_STATE_ROOT > /dev/null || return $?
    done
    evermatter_process_setting EVERMATTER_HOSTED_STATE_ROOT > /dev/null
}

# Read one setting out of <repo>/.env, or nothing.
evermatter_dotenv_value() {
    local repo_root="$1" name="$2"
    evermatter_dotenv_file_value "$repo_root/.env" "$name"
}

# True when $1 is the platform's default unit rather than a second service
# (such as a client cell on another port) installed beside it.
evermatter_unit_is_default() {
    local unit="${1:-}" default
    default="$(evermatter_unit_file)" || return 1
    [[ -n "$unit" && "$unit" -ef "$default" ]]
}

# One literal name out of the environment a rendered unit gives its service, for
# evermatter_resolve_setting. The unit's Environment= assignments come first, split
# the way systemd splits them (a later assignment wins); systemd applies each
# EnvironmentFile= after them, so a file that sets the name wins.
evermatter_unit_env_lookup() {
    local name="$1" unit="$2" python="$3" value="" present=1 env_file line
    if [[ "$(uname -s)" == "Darwin" ]]; then
        [[ -x /usr/libexec/PlistBuddy ]] || return 1
        value="$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$name" "$unit" 2>/dev/null)" \
            || return 1
        printf '%s' "$value"
        return 0
    fi
    if value="$("$python" - "$unit" "$name" <<'PY'
import shlex
import sys
from pathlib import Path

found = False
value = ""
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    if line.startswith("Environment="):
        for word in shlex.split(line.partition("=")[2]):
            key, sep, rest = word.partition("=")
            if sep and key == sys.argv[2]:
                found = True
                value = rest
print(value, end="")
raise SystemExit(0 if found else 1)
PY
)"; then
        present=0
    else
        value=""
    fi
    while IFS= read -r env_file; do
        env_file="${env_file#-}"
        if line="$(evermatter_dotenv_file_lookup "$name" "$env_file")"; then
            value="$line"
            present=0
        fi
    done < <(sed -n 's|^EnvironmentFile=||p' "$unit")
    (( present == 0 )) || return 1
    printf '%s' "$value"
}

# Read one setting out of the environment a rendered unit gives its service, under
# any of its names, or nothing. A second service's settings live in its own unit,
# never in the checkout's .env, which describes the default service.
evermatter_unit_env_value() {
    local unit="$1" name="$2" python="${3:-python3}"
    [[ -f "$unit" ]] || return 0
    evermatter_resolve_setting evermatter_unit_env_lookup \
        "the service environment of $unit" "$name" "$unit" "$python"
}

# Print the name of the per-user uv tool that owns the CLI, `evermatter` or, for
# an install made before the rename, `exomem`; fail when there is none.  Looking
# at the registry, rather than merely `command -v exomem`, avoids taking over an
# independently managed pip/pipx command in auto mode.  A tool keeps upgrading
# under its own name: installing the other name beside it would collide on the
# shared `exomem` and `kb` executables.
evermatter_uv_tool_name() {
    command -v uv >/dev/null 2>&1 || return 1
    local listing name
    listing="$(uv tool list 2>/dev/null)" || return 1
    for name in evermatter exomem; do
        if grep -Eq "^${name}([[:space:]]|\$)" <<< "$listing"; then
            printf '%s\n' "$name"
            return 0
        fi
    done
    return 1
}

# Align the lean user-facing command with the exact release verified from the
# live service.  The service keeps its selected extras; duplicating its media/ML
# stack into the uv-tool environment would waste gigabytes and is not parity.
evermatter_sync_uv_cli() {
    local mode="$1" service_version="$2"
    case "$mode" in
        never)
            echo "CLI sync disabled (--cli-sync never)."
            return 0
            ;;
        auto)
            if ! evermatter_uv_tool_name >/dev/null; then
                echo "No uv tool named evermatter or exomem is installed; auto mode will not install one."
                return 0
            fi
            ;;
        always) ;;
        *)
            echo "invalid CLI sync mode: $mode" >&2
            return 2
            ;;
    esac
    command -v uv >/dev/null 2>&1 || {
        echo "uv is required for CLI sync; install uv or use --cli-sync never." >&2
        return 1
    }
    [[ -n "$service_version" ]] || {
        echo "cannot sync the CLI without a verified live service version." >&2
        return 1
    }
    local tool
    tool="$(evermatter_uv_tool_name || echo evermatter)"
    echo "Aligning lean uv-tool CLI to $tool==$service_version..."
    # uv installs the entry points into a private directory, and this links them into uv's public bin
    # directory. An entry point uv wrote into the public directory would replace a launcher the operator
    # keeps there, and every later reinstall or uninstall deletes each path uv's receipt names.
    local bin_dir private_dir saved name entry status=0
    bin_dir="$(uv tool dir --bin 2>/dev/null || true)"
    private_dir="$(evermatter_uv_cli_bin_dir)"
    mkdir -p "$private_dir"
    # The first install into the private directory deletes the entry points that the old receipt names
    # in the public one, an operator launcher among them. Keep those and put them back.
    saved="$(mktemp -d)"
    for name in evermatter exomem kb; do
        if [[ -n "$bin_dir" && -f "$bin_dir/$name" && ! -L "$bin_dir/$name" ]]; then
            cp -p "$bin_dir/$name" "$saved/$name"
        fi
    done
    UV_TOOL_BIN_DIR="$private_dir" uv tool install --force "$tool==$service_version" --compile-bytecode || status=$?
    for name in evermatter exomem kb; do
        if [[ -f "$saved/$name" ]]; then
            rm -f "$bin_dir/$name"
            mv "$saved/$name" "$bin_dir/$name"
        fi
    done
    rmdir "$saved" 2>/dev/null || true
    # Link through the private entry, so a later reinstall into the private directory needs no relink.
    if [[ -n "$bin_dir" ]]; then
        mkdir -p "$bin_dir"
        for entry in "$private_dir"/*; do
            [[ -e "$entry" ]] || continue
            name="${entry##*/}"
            if [[ -e "$bin_dir/$name" && ! -L "$bin_dir/$name" ]]; then
                echo "Kept the operator launcher $bin_dir/$name"
                continue
            fi
            ln -sfn "$entry" "$bin_dir/$name"
        done
    fi
    return "$status"
}

# The private directory that the managed CLI sync gives uv for the CLI's entry points.
evermatter_uv_cli_bin_dir() {
    printf '%s\n' "${XDG_DATA_HOME:-$HOME/.local/share}/evermatter/cli-bin"
}

# The repair command that a CLI verification failure names: the same install the sync runs.
evermatter_uv_cli_repair_command() {
    printf "UV_TOOL_BIN_DIR='%s' uv tool install --force %s==%s" "$(evermatter_uv_cli_bin_dir)" "$1" "$2"
}

evermatter_managed_manifest_path() {
    if [[ -n "${EVERMATTER_MANAGED_INSTALL_MANIFEST:-}" ]]; then
        printf '%s\n' "$EVERMATTER_MANAGED_INSTALL_MANIFEST"
    elif [[ "$(uname -s)" == "Darwin" ]]; then
        printf '%s\n' "$(evermatter_config_root)/managed-install.json"
    else
        printf '%s\n' "$(evermatter_config_root)/managed-install.json"
    fi
}

evermatter_write_managed_manifest() {
    local python="$1" service_version="$2" service_profile="$3" service_target="$4"
    local vault_root="${5:-}" path
    path="$(evermatter_managed_manifest_path)"
    "$python" - "$path" "$service_version" "$service_profile" "$service_target" "$vault_root" <<'PY'
import json
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
payload = {
    "schema_version": 1,
    "service_version": sys.argv[2],
    "service_profile": sys.argv[3],
    "service_target": sys.argv[4],
    "cli_profile": "lean",
    "cli_route": "direct",
}
# Local CLI commands read the service's vault from here when the shell does not name one.
if sys.argv[5]:
    payload["vault_root"] = sys.argv[5]
temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
os.chmod(temporary, 0o600)
os.replace(temporary, path)
PY
    echo "Managed install manifest: $path"
}

# The manifest names ONE service: the one the CLI and TUI route to. Only the
# default unit, or the service the manifest already names, may rewrite it; a
# second service on this machine leaves it where it points. While the default
# unit is installed, a second service also leaves an absent manifest absent:
# the default service writes it at its own next upgrade. With no default unit,
# the second service is the only one here and may write it.
evermatter_write_owned_managed_manifest() {
    local unit="$1" python="$2" service_version="$3" service_profile="$4" service_target="$5"
    local vault_root="${6:-}" path current="" default_unit=""
    path="$(evermatter_managed_manifest_path)"
    if ! evermatter_unit_is_default "$unit" && [[ ! -f "$path" ]] \
        && default_unit="$(evermatter_unit_file)" && [[ -f "$default_unit" ]]; then
        echo "Managed install manifest left absent: $unit is not the default service."
        return 0
    fi
    if ! evermatter_unit_is_default "$unit" && [[ -f "$path" ]]; then
        # An unreadable manifest is the default service's to repair, not ours to claim.
        current="$("$python" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("service_target") or "")' "$path" 2>/dev/null || true)"
        if [[ "$current" != "$service_target" ]]; then
            echo "Managed install manifest left on ${current:-its unreadable contents}: $unit is not the service it names."
            return 0
        fi
    fi
    # The unit's own environment names the vault the service serves. The field is optional.
    [[ -n "$vault_root" ]] \
        || vault_root="$(evermatter_unit_env_value "$unit" EVERMATTER_VAULT_PATH "$python")" \
        || vault_root=""
    evermatter_write_managed_manifest \
        "$python" "$service_version" "$service_profile" "$service_target" "$vault_root"
}

# After the installer verifies a service, keep the manifest's vault_root on the vault that service now
# serves. `evermatter intake` opens that vault, and a CLI writer reads the service's read-only mode for
# it. A rebind that failed once and was resumed has already rewritten service.env, so the move keys on
# the vault the manifest names, not on whether this run changed service.env. Only a manifest whose target
# is this service moves, so the manifest never names one service's address beside another's vault; one
# that names another target (a second service, or this one before a port change) waits for upgrade.sh,
# which writes the whole manifest. Only the vault moves, an absent or unreadable manifest is upgrade.sh's
# to write, and a relative vault would leave the manifest naming no vault.
evermatter_sync_managed_manifest_vault() {
    local python="$1" vault="$2" target="$3" path outcome
    path="$(evermatter_managed_manifest_path)"
    [[ -f "$path" ]] || return 0
    outcome="$("$python" - "$path" "$vault" "$target" <<'PY'
import json
import os
import sys
from pathlib import Path

path, vault, target = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, ValueError):
    payload = None
if not isinstance(payload, dict) or payload.get("schema_version") != 1:
    # Only the version that evermatter_write_managed_manifest writes; install_info refuses any other.
    print("unreadable")
    raise SystemExit(0)
if payload.get("service_target") != target:
    print("other")
    raise SystemExit(0)
if not os.path.isabs(vault):
    print("relative")
    raise SystemExit(0)
current = payload.get("vault_root")
if isinstance(current, str) and (current == vault or os.path.realpath(current) == os.path.realpath(vault)):
    print("same")
    raise SystemExit(0)
payload["vault_root"] = vault
temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
os.chmod(temporary, 0o600)
os.replace(temporary, path)
print("moved")
PY
)" || return 1
    case "$outcome" in
        moved) echo "Managed install manifest now names the vault $vault: $path" ;;
        other) echo "Managed install manifest left as is: it names another service address; the next upgrade rewrites it." ;;
        relative) echo "warning: managed install manifest left as is: the vault path $vault is relative" >&2 ;;
        unreadable) echo "Managed install manifest left as is: it is unreadable or another version; the next upgrade rewrites it." ;;
    esac
}

# Verify each PATH-visible console script, not just the first shim.  A stale
# shadowed command is a split install waiting to reappear after PATH changes.
evermatter_verify_visible_clis() {
    local expected="$1" python="$2" require_one="${3:-0}"
    local found=0 command_name executable output actual tool
    tool="$(evermatter_uv_tool_name || echo evermatter)"
    for command_name in evermatter exomem kb; do
        while IFS= read -r executable; do
            [[ -n "$executable" ]] || continue
            found=1
            if ! output="$("$executable" --version --json 2>&1)"; then
                echo "CLI verification failed: $executable does not support --version --json. Repair with: $(evermatter_uv_cli_repair_command "$tool" "$expected")" >&2
                return 1
            fi
            if ! actual="$(printf '%s' "$output" | "$python" -c 'import json,sys; print(json.load(sys.stdin).get("version", ""))')"; then
                echo "CLI verification failed: $executable returned invalid version JSON. Repair with: $(evermatter_uv_cli_repair_command "$tool" "$expected")" >&2
                return 1
            fi
            if [[ "$actual" != "$expected" ]]; then
                echo "CLI/service split: $executable reports '$actual' while the live service reports '$expected'. Repair with: $(evermatter_uv_cli_repair_command "$tool" "$expected")" >&2
                return 1
            fi
            echo "Verified $executable -> Evermatter $actual"
        done < <(type -a -p "$command_name" 2>/dev/null | awk '!seen[$0]++')
    done
    if [[ "$require_one" == 1 && "$found" == 0 ]]; then
        echo "CLI sync completed but none of evermatter, exomem or kb is visible on PATH. Run 'uv tool update-shell', open a new shell, and retry." >&2
        return 1
    fi
}

# --- Unattended launcher refresh (upgrade.sh --unattended / --refresh-launcher) ----------------

# The supervisor revision of the venv that interpreter $1 runs: a digest of its installed supervisor
# and operator modules, read as files and never imported. Fails when the venv cannot be read.
evermatter_supervisor_revision() {
    "$1" -I "$EXOMEM_SERVICE_COMMON_DIR/supervisor-revision.py" digest 2>/dev/null
}

# Whether release $2 is newer than release $3, read by interpreter $1: 0 when it is, 1 when it is not,
# 2 when either version cannot be read. Never a version comparison by `sort -V`: a pre-release sorts wrong.
evermatter_release_is_newer() {
    local status=0
    "$1" "$EXOMEM_SERVICE_COMMON_DIR/supervisor-revision.py" newer "$2" "$3" 2>/dev/null || status=$?
    return "$status"
}

# The extras of an install profile, from the one table the managed operator stages releases by. Printed
# without brackets; empty for `lean`. Fails for a profile that table does not define.
evermatter_profile_extras() {
    local python="$1" profile="$2"
    "$python" -c 'import sys; from exomem.service_upgrade import PROFILES; print(PROFILES[sys.argv[1]])' "$profile" 2>/dev/null
}

# Whether $1 names one unit's cgroup: an absolute path below the root, with no parent step. A caller
# checks this before a stop, because an empty or malformed value cannot prove anything after it.
evermatter_cgroup_is_usable() {
    [[ "$1" == /* && "$1" != "/" && "$1" != *..* ]]
}

# Prove that no process remains in the stopped unit's cgroup. The service id's ControlGroup is read
# before the stop, as it is gone after. An absent cgroup directory is a proof of its own.
evermatter_assert_cgroup_empty() {
    local group="$1"
    if ! evermatter_cgroup_is_usable "$group"; then
        echo "invalid service cgroup '$group'; maintenance refused." >&2
        return 1
    fi
    "${2:-$VENV_PYTHON}" -I "$EXOMEM_MANAGED_STOP_TOOL" assert-cgroup-empty "/sys/fs/cgroup$group"
}

# The report of the latest unattended install, in the managed runtime directory. `evermatter doctor`
# reads it as `upgrade.unattended`. The name is managed_runtime.UNATTENDED_REPORT, which the shell cannot
# import; tests/test_unattended_install.py fails when the two differ.
EXOMEM_UNATTENDED_REPORT_NAME="unattended-install.json"

# Write the report: owner-only (0600) in the owner-only runtime directory, replaced atomically.
# Args: interpreter, runtime directory, then key=value pairs. `refreshed` is a boolean and `triggers`
# a comma-separated list; every other value is text. An empty value is left out.
evermatter_write_unattended_report() {
    local python="$1" runtime="$2"
    shift 2
    "$python" - "$runtime" "$EXOMEM_UNATTENDED_REPORT_NAME" "$@" <<'PY'
import json
import os
import sys
import tempfile

runtime, name, *pairs = sys.argv[1:]
info = os.lstat(runtime)
if info.st_uid != os.getuid() or info.st_mode & 0o077:
    raise SystemExit("the runtime directory is not owner-only; the report was not written")
report = {"schema": 1}
for pair in pairs:
    key, _, value = pair.partition("=")
    if not value:
        continue
    if key == "refreshed":
        report[key] = value == "true"
    elif key == "triggers":
        report[key] = value.split(",")
    else:
        report[key] = value
descriptor, temporary = tempfile.mkstemp(prefix=".unattended-", dir=runtime)
try:
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, os.path.join(runtime, name))
    directory = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
except BaseException:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    raise
PY
}

# Say in plain words what an upgrade did with the vault's files and store. Reads the operator's result or status
# JSON on stdin, and prints nothing for a release that moves no vault.
evermatter_store_outcome() {
    local python="$1"
    "$python" -c '
import json, sys
result = json.load(sys.stdin)
handoff = result.get("handoff") or (result.get("last_transition") or {}).get("handoff") or {}
record = handoff.get("vault_store") or {}
state, reason = record.get("state"), str(record.get("reason") or "").rstrip(".")
held = record.get("in_store") or (record.get("migration") or {}).get("in_store")
stored = ""
partial = ""
if isinstance(held, dict) and (held.get("pages") or held.get("collections")):
    count = held.get("collections") or 0
    collections = "{} collection{}".format(count, "" if count == 1 else "s")
    if held.get("collections_set_aside") and not held.get("pages"):
        stored = " The vault has {} that it cannot reach.".format(collections)
    elif not held.get("pages"):
        partial = "{} {} already in the store. The pages are still in files.".format(
            collections, "is" if count == 1 else "are")
    elif count:
        stored = " In the store: the pages and {}.".format(collections)
    else:
        stored = " In the store: the pages, and no collections."
if isinstance(held, dict) and held.get("collections_unfinished"):
    try:
        from evermatter.vault_store.default_migration import COLLECTIONS_UNFINISHED_MESSAGE
    except ImportError:
        # A previous release can report pending collections without shipping the shared notice.
        COLLECTIONS_UNFINISHED_MESSAGE = ("The step that moves the collections did not finish. "
                                          "See \"A pending migration\" in docs/managed-service-upgrades.md.")
    stored += " " + COLLECTIONS_UNFINISHED_MESSAGE
if isinstance(held, dict) and held.get("collections_set_aside"):
    stored += (" The state directory of the vault holds no collections.sqlite, so no collection can be read or saved. "
               "Stop the service, rename the most recently modified collections.sqlite.superseded-<suffix> there back "
               "to collections.sqlite, as docs/managed-service-upgrades.md describes under \"A migrator that timed "
               "out or left the store unsafe\", start the service, then upgrade again.")
if state == "migrated":
    late = ", but the move also reported: " + reason if reason else ""
    print("The vault moved into the store{}.{}".format(late, stored))
elif state == "already-store":
    print("The vault was in the store already.")
elif state == "declined":
    opening = partial + " This upgrade was told not to move the vault." if partial else (
        "The vault stays in files, because this upgrade was told not to move it.")
    print(opening + " "
          "The next upgrade moves it, unless you decline again or the service environment sets "
          "EVERMATTER_KEEP_VAULT_IN_FILES=1.{}".format(stored))
elif state == "refused":
    # These outcomes leave the move to the owner.
    settled = reason.startswith(("VAULT_STORE_ROLLED_BACK", "VAULT_STORE_KEPT_IN_FILES", "VAULT_STORE_AUTOMATIC_MOVE_SUSPENDED"))
    again = "" if settled else (" The next upgrade tries again, unless the service environment sets "
                                "EVERMATTER_KEEP_VAULT_IN_FILES=1.")
    print("{} Reason: {}.{}{}".format(partial or "The vault stays in files.", reason or "not recorded", stored, again))
elif state is not None:
    print("It is unknown whether the vault is in the store. Reason: {}. `evermatter store-mode status` shows "
          "what is in the store.".format(reason or "the move did not finish"))
' 2>/dev/null
}

# Print the report's outcome, failed step and next step, or nothing when there is no report.
evermatter_print_unattended_report() {
    local python="$1" runtime="$2"
    "$python" - "$runtime/$EXOMEM_UNATTENDED_REPORT_NAME" <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        report = json.load(handle)
except (OSError, ValueError):
    raise SystemExit(0)
line = "Unattended install: " + str(report.get("outcome", "unknown"))
if report.get("step"):
    line += " at " + str(report["step"])
print(line)
for key, label in (("detail", "Detail"), ("vault_store", "Vault"), ("restored_version", "Launcher restored to"), ("warm_state", "Matrix warm"), ("next_step", "Next step")):
    if report.get(key):
        print(f"  {label}: {report[key]}")
PY
}

# Run `uv venv` with the Python that src/evermatter/service_python.py names, for the service environment $1. That
# Python lives beside the environment. In uv's shared directory, the download would move a link that other programs'
# environments start through, and change their Python too.
evermatter_uv_service_venv() {
    local venv="$1"
    shift
    UV_PYTHON_INSTALL_DIR="$venv-python" uv venv --managed-python \
        --python "$(sed -n 's/^REQUEST = "\([^"]*\)"$/\1/p' "$EXOMEM_SERVICE_PYTHON_TOOL")" "$@"
}

evermatter_explain_old_python() {
    echo "warning: the service keeps a Python whose SQLite can be too old for the Rust save core, so saves go through" \
        "Python. $1" >&2
}
EXOMEM_UV_LACKS_PYTHON="uv could not provide a newer one. Update uv with 'uv self update' or allow it to download \
Python; the next upgrade tries again."

evermatter_create_service_venv() {
    evermatter_uv_service_venv "$1" "$1" && return 0
    evermatter_explain_old_python "$EXOMEM_UV_LACKS_PYTHON"
    uv venv "$1" --python 3.13
}

# Before an upgrade stops anything: fetch the service Python when the SQLite of interpreter $1 is too old. Returns 0
# when $1 needs nothing, 1 when evermatter_move_service_venv can move it, and 2 when it has to stay. The upgrade
# goes on in each case.
evermatter_fetch_service_python() {
    local python="$1" venv="${1%/bin/python}" scratch status=1
    ! "$python" -I "$EXOMEM_SERVICE_PYTHON_TOOL" >/dev/null 2>&1 || return 0
    if ! grep -qE '^version(_info)? = 3\.13(\.|$)' "$venv/pyvenv.cfg" 2>/dev/null; then
        evermatter_explain_old_python "$venv is not a Python 3.13 environment, so a move would lose its packages."
        return 2
    fi
    scratch="$(mktemp -d)" || return 2
    echo "Fetching a Python with a newer SQLite for the service..." >&2
    if ! evermatter_uv_service_venv "$venv" --quiet "$scratch/python"; then
        evermatter_explain_old_python "$EXOMEM_UV_LACKS_PYTHON"
        status=2
    fi
    rm -rf -- "$scratch"
    return "$status"
}

# Move the environment of interpreter $1 to the fetched Python and keep its packages. Its service must be stopped.
evermatter_move_service_venv() {
    local venv="${1%/bin/python}"
    evermatter_uv_service_venv "$venv" --quiet --allow-existing "$venv" \
        || evermatter_explain_old_python "$EXOMEM_UV_LACKS_PYTHON"
}

# Let the release that interpreter $1 runs fetch its own read engine. Python answers every read without one, so
# neither a failure nor an older release, which has no such step, ends an install.
evermatter_add_read_engine() {
    # The limit that the operator sets for a staged release (`service_upgrade.READ_ENGINE_SECONDS`), for an index that
    # sends its answer drop by drop. A system without `timeout` is no Linux, and there the step has nothing to do.
    local limit=()
    ! command -v timeout >/dev/null || limit=(timeout 240)
    ${limit[@]+"${limit[@]}"} "$1" -I -m evermatter.read_engine_install >&2 \
        || echo "The read engine was not added. The service answers every read in Python." >&2
}

evermatter_install_lock() {
    local python="$1" lock="$2"
    shift 2
    [[ "$lock" != *.txt ]] || set -- "$@" --require-hashes
    uv pip install "$@" --python "$python" --requirements "$lock" --compile-bytecode
}

# The lock that a release artifact carries for a profile, read from a scratch venv so that a failed
# read changes nothing in the target. Prints the lock's path inside $4, or nothing for a release
# without locks. The caller removes $4.
evermatter_release_lock_probe() {
    local python="$1" profile="$2" requirement="$3" scratch="$4"
    uv venv --quiet --python "$python" "$scratch/lock-probe" \
        && uv pip install --quiet --python "$scratch/lock-probe/bin/python" --no-deps "$requirement" \
        && "$scratch/lock-probe/bin/python" -I "$EXOMEM_INSTALL_INFO_TOOL" "$profile"
}

# Install a release, then the lock its artifact carries ($3; empty for a release without locks).
# A release without locks installs once with the caller's flags, so `--upgrade` still refreshes its dependencies.
evermatter_install_release() {
    local python="$1" requirement="$2" lock="$3"
    shift 3
    if [[ -z "$lock" ]]; then
        uv pip install "$@" --python "$python" "$requirement" --compile-bytecode
        return
    fi
    uv pip install "$@" --python "$python" --no-deps "$requirement" --compile-bytecode || return 1
    evermatter_install_lock "$python" "$lock"
}

# Install a release with the lock its own artifact carries. The lock is read before the target changes.
evermatter_install_managed() {
    local python="$1" profile="$2" requirement="$3" scratch lock status=0
    shift 3
    scratch="$(mktemp -d)" || return 1
    if ! lock="$(evermatter_release_lock_probe "$python" "$profile" "$requirement" "$scratch")"; then
        echo "could not read the dependency lock of $requirement" >&2
        rm -rf -- "$scratch"
        return 1
    fi
    # `|| status=$?` keeps a caller's errexit from leaving the scratch venv behind.
    evermatter_install_release "$python" "$requirement" "$lock" "$@" || status=$?
    rm -rf -- "$scratch"
    return "$status"
}
