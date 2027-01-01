#!/usr/bin/env bash
# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# Restart the Evermatter background service after a .env edit.
#   macOS -> the decided launchd agent;  Linux -> the decided systemd --user service.
# Archives the app log so the post-restart tail shows only this session,
# then tails it. Cross-platform counterpart to scripts/restart.ps1 (Windows).
#
# Usage: bash scripts/restart.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$REPO_ROOT/logs"
# The app log under either product name; a folder that holds the old name keeps it.
APP_LOGS=("$LOG_DIR/exomem.log" "$LOG_DIR/evermatter.log")

. "$SCRIPT_DIR/_service-common.sh"
# When this script starts in the checkout, its doctor commands read the .env there, also from a release environment.
export EVERMATTER_FOLDER_ENV="$REPO_ROOT"

LABEL="$(evermatter_label)"
SERVICE_NAME="$(evermatter_service_name)"

# The profile may be named under any of its names in the process environment.
PROFILE="$(evermatter_process_setting EVERMATTER_PROFILE)"
PROFILE="${PROFILE:-hybrid}"

# --- Preflight against the venv the service ACTUALLY runs ------------------------
# This script used to restart blind. Its Windows twin gates on `doctor` first, and
# the same reasoning applies here: a restart that brings the service back broken is
# worse than refusing to restart, because the failure surfaces later and elsewhere.
# Gate the interpreter recorded in the installed unit, never "$REPO_ROOT/.venv" --
# a release install does not run the repo venv.
SERVICE_PY="$(evermatter_service_python || true)"
if [[ -n "$SERVICE_PY" && -x "$SERVICE_PY" ]]; then
    DOCTOR_ARGS=(-m exomem doctor --profile "$PROFILE")
    VAULT="$(evermatter_dotenv_value "$REPO_ROOT" EVERMATTER_VAULT_PATH)"
    [[ -z "$VAULT" ]] && VAULT="$(evermatter_process_setting EVERMATTER_VAULT_PATH)"
    [[ -n "$VAULT" ]] && DOCTOR_ARGS+=(--vault "$VAULT")
    echo "Preflight: evermatter doctor --profile $PROFILE..."
    if ! "$SERVICE_PY" "${DOCTOR_ARGS[@]}"; then
        echo "Doctor preflight failed for profile '$PROFILE'; service NOT restarted." >&2
        echo "Fix the findings, or set EVERMATTER_PROFILE to the profile this box runs." >&2
        exit 1
    fi
else
    echo "Could not resolve the service interpreter from the installed unit; skipping preflight." >&2
fi

if [[ "$(uname -s)" == Linux ]]; then
    UNIT_FILE="$(evermatter_unit_file)"
    if evermatter_service_is_managed "$UNIT_FILE"; then
        if [[ -z "$SERVICE_PY" || ! -x "$SERVICE_PY" ]]; then
            echo "Could not verify the installed launcher. The managed unit was not restarted." >&2
            exit 1
        fi
        RUNTIME_DIR="$(evermatter_managed_runtime_dir "$UNIT_FILE" "$SERVICE_PY")"
        SERVICE_ID="$(evermatter_service_id "$UNIT_FILE")"
        if [[ -z "$RUNTIME_DIR" ]] || ! evermatter_lock_managed_operator "$RUNTIME_DIR" MANAGED_OPERATOR_FD; then
            echo "Could not reserve the managed unit. Retry after the other managed operation finishes." >&2
            exit 1
        fi
        "$SERVICE_PY" -I "$EXOMEM_MANAGED_STOP_TOOL" verify-unit-runtime \
            "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$SERVICE_PY"
        STOP_INTENT="$("$SERVICE_PY" -I "$EXOMEM_MANAGED_STOP_TOOL" status "$RUNTIME_DIR")"
        TRANSITION_RECEIPT="$(evermatter_transition_receipt_path "$SERVICE_ID")"
        if ! evermatter_assert_no_launcher_recovery "$SERVICE_PY" "$RUNTIME_DIR"; then
            echo "The launcher refresh needs recovery. Run scripts/upgrade.sh --refresh-launcher --resume-stopped-transition before restarting." >&2
            exit 1
        fi
        if [[ "$STOP_INTENT" != null || -e "$RUNTIME_DIR/transition.json" || -L "$RUNTIME_DIR/transition.json" \
            || -e "$TRANSITION_RECEIPT" || -L "$TRANSITION_RECEIPT" ]]; then
            echo "A managed transition needs recovery. Check managed status and finish recovery before restarting." >&2
            exit 1
        fi
    fi
fi

# Archive the app log (instead of truncating it) so the post-restart tail
# shows only this session while the previous session's diagnostics are still
# recoverable from logs/archive/, keeping the newest 10 archives.
ARCHIVE_DIR="$LOG_DIR/archive"
for LOG in "${APP_LOGS[@]}"; do
    [[ -s "$LOG" ]] || continue
    mkdir -p "$ARCHIVE_DIR"
    PRODUCT="$(basename "$LOG" .log)"
    mv "$LOG" "$ARCHIVE_DIR/$PRODUCT-$(date -u +%Y%m%d-%H%M%S).log"
    # Keep the newest 10 archives; oldest-first so `tail` drops the survivors.
    ls -1t "$ARCHIVE_DIR/$PRODUCT"-*.log 2>/dev/null | tail -n +11 | while IFS= read -r stale; do
        rm -f -- "$stale"
    done
done

case "$(uname -s)" in
    Darwin)
        launchctl kickstart -k "gui/$(id -u)/$LABEL"
        echo "Restarted launchd agent '$LABEL'."
        ;;
    Linux)
        systemctl --user restart "$SERVICE_NAME"
        if [[ -n "${MANAGED_OPERATOR_FD:-}" ]]; then
            exec {MANAGED_OPERATOR_FD}>&-
        fi
        echo "Restarted systemd user service '$SERVICE_NAME'."
        ;;
    *)
        echo "Unsupported platform $(uname -s). On Windows use scripts/restart.ps1." >&2
        exit 1
        ;;
esac

# Give the app a beat to write its startup banner, then tail.
sleep 2
# Whichever name the started release writes; both were archived above.
LOG="${APP_LOGS[0]}"
[[ -s "$LOG" ]] || LOG="${APP_LOGS[1]}"
if [[ -s "$LOG" ]]; then
    echo
    echo "Log tail:"
    tail -n 8 "$LOG"
else
    echo "No app log in $LOG_DIR yet — service may still be initializing." >&2
fi
