#!/usr/bin/env bash
# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# shellcheck source-path=SCRIPTDIR
# Upgrade the installed Evermatter service to the current release, in one command.
# macOS -> the decided launchd agent;  Linux -> the decided systemd --user service.
# Cross-platform counterpart to scripts/upgrade.ps1 (Windows).
#
# This exists because the service runs a PyPI-backed venv that is NOT the repo
# checkout, so `git pull` does nothing to it and nothing compared the two. The
# Windows box was found five releases behind for exactly that reason.
#
# Usage:
#   bash scripts/upgrade.sh
#   bash scripts/upgrade.sh --profile media
#   bash scripts/upgrade.sh --package-version 0.25.4   # pin instead of latest
#   bash scripts/upgrade.sh --cli-sync always          # install CLI if absent
#   bash scripts/upgrade.sh --resume-stopped-transition # roll forward after failure
#   bash scripts/upgrade.sh --resume                    # managed: finish a failed handoff
#   bash scripts/upgrade.sh --unattended                # managed: refresh a drifted launcher when due, then upgrade
#   bash scripts/upgrade.sh --refresh-launcher          # managed: refresh the launcher now; stage no release
#   bash scripts/upgrade.sh --refresh-launcher --package-version 0.25.4  # managed: refresh, then upgrade to it
#   bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition  # managed: finish a refresh that stopped
#   bash scripts/upgrade.sh --decline-store-migration   # managed: keep the vault in files during this upgrade
#   bash scripts/upgrade.sh --unit-file ~/Library/LaunchAgents/com.exomem.http.plist
# A managed --resume takes the --unit-file, --profile and --cli-sync of the failed run.
# --unattended and --refresh-launcher run as a transient user unit; docs/managed-service-upgrades.md has the rest.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

. "$SCRIPT_DIR/_service-common.sh"
# When this script starts in the checkout, its doctor commands read the .env there, also from a release environment.
export EVERMATTER_FOLDER_ENV="$REPO_ROOT"
# A release environment takes no uv from the folder it runs in, so the pinned one of this checkout is named.
UPGRADE_UV="$(evermatter_process_setting EVERMATTER_UV)"
if [[ -z "$UPGRADE_UV" && -x "$REPO_ROOT/.uvbin/uv" ]]; then
    UPGRADE_UV="$REPO_ROOT/.uvbin/uv"
    evermatter_export_setting EVERMATTER_UV "$UPGRADE_UV"
fi

LABEL="$(evermatter_label)"
SERVICE_NAME="$(evermatter_service_name)"
# The unattended launcher refresh and its run state (UNATT_*).
# shellcheck source=_unattended-upgrade.sh
. "$SCRIPT_DIR/_unattended-upgrade.sh"

PROFILE="standard"
PACKAGE_VERSION=""
VAULT=""
RESUME_STOPPED_TRANSITION=0
RESUME=0
CLI_SYNC="auto"
UNIT_FILE=""
# The descriptor of the unit-name lock that managed_hold_unit_names takes.
MANAGED_UNIT_LOCK_FD=""
SERVICE_PYTHON_STATUS=""   # evermatter_fetch_service_python's status, once it ran
UNATTENDED=0
REFRESH_LAUNCHER=0
DECLINE_STORE_MIGRATION=0
# The unattended run re-executes this script inside a transient unit with the same arguments.
ORIGINAL_ARGS=("$@")

die() {
    echo "upgrade: $*" >&2
    unattended_detail "$*"
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --profile)         PROFILE="${2:?}"; shift 2 ;;
        --package-version) PACKAGE_VERSION="${2:?}"; shift 2 ;;
        --vault)           VAULT="${2:?}"; shift 2 ;;
        --cli-sync)        CLI_SYNC="${2:?}"; shift 2 ;;
        --unit-file)       UNIT_FILE="${2:?}"; shift 2 ;;
        --resume-stopped-transition) RESUME_STOPPED_TRANSITION=1; shift ;;
        --resume)          RESUME=1; shift ;;
        --unattended)      UNATTENDED=1; shift ;;
        --refresh-launcher) REFRESH_LAUNCHER=1; shift ;;
        --decline-store-migration) DECLINE_STORE_MIGRATION=1; shift ;;
        --skip-restart)    die "--skip-restart is unavailable during state-root migration; a target install must complete offline migration and restart or remain stopped on failure" ;;
        -h|--help)         sed -n '2,24p' "$0"; exit 0 ;;
        *)                 die "unknown option: $1" ;;
    esac
done

case "$PROFILE" in
    lean|onnx|hybrid|standard|media) ;;
    *) die "profile must be lean, onnx, hybrid, standard, or media (got: $PROFILE)" ;;
esac
case "$CLI_SYNC" in
    auto|always|never) ;;
    *) die "cli sync must be auto, always, or never (got: $CLI_SYNC)" ;;
esac
# The resume command printed after a failure repeats the mode the operator chose.
CLI_SYNC_REQUESTED="$CLI_SYNC"
if [[ "$RESUME" == 1 ]]; then
    [[ -z "$PACKAGE_VERSION" ]] || die "--resume finishes the recorded target; --package-version is unavailable"
    [[ "$RESUME_STOPPED_TRANSITION" == 0 ]] \
        || die "--resume is for managed units and --resume-stopped-transition for the others; pass one"
fi
if [[ "$RESUME" == 1 && "$DECLINE_STORE_MIGRATION" == 1 ]]; then
    die "--resume keeps the choice of the failed run; pass --decline-store-migration when you start an upgrade"
fi
if [[ "$RESUME" == 1 && ( "$UNATTENDED" == 1 || "$REFRESH_LAUNCHER" == 1 ) ]]; then
    die "--resume finishes a recorded transition; --unattended and --refresh-launcher start a new run"
fi
if [[ "$UNATTENDED" == 1 && "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
    die "--unattended starts a new run; to finish a refresh that stopped the unit, pass --refresh-launcher --resume-stopped-transition"
fi

OS="$(uname -s)"
case "$OS" in
    Darwin)
        UNIT_DIR="$HOME/Library/LaunchAgents"
        UNIT_GLOB="$LABEL*.plist"
        DEFAULT_UNIT="$UNIT_DIR/$LABEL.plist"
        ;;
    Linux)
        UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
        UNIT_GLOB="$SERVICE_NAME*.service"
        DEFAULT_UNIT="$UNIT_DIR/$SERVICE_NAME.service"
        ;;
    *)  die "unsupported platform $OS; on Windows use scripts/upgrade.ps1" ;;
esac

if [[ -n "$UNIT_FILE" ]]; then
    [[ -f "$UNIT_FILE" ]] || die "--unit-file not found: $UNIT_FILE"
elif [[ -f "$DEFAULT_UNIT" ]]; then
    UNIT_FILE="$DEFAULT_UNIT"
else
    # A hand-rolled install may register a suffixed label (com.exomem.http), so
    # say what was searched and what turned up rather than implying nothing is
    # installed. Suffixed units are reported, never auto-selected: the upgrade
    # reads the service venv out of the rendered unit, so guessing wrong fails
    # later and far less legibly than refusing here.
    shopt -s nullglob
    CANDIDATES=("$UNIT_DIR"/$UNIT_GLOB)
    shopt -u nullglob
    MSG="no installed service found at $DEFAULT_UNIT (searched $UNIT_DIR for $UNIT_GLOB)."
    if (( ${#CANDIDATES[@]} )); then
        MSG="$MSG Found ${#CANDIDATES[@]} similarly-named unit(s): ${CANDIDATES[*]}."
        MSG="$MSG That is a label mismatch, not a missing install."
        MSG="$MSG Re-run with --unit-file <path> if the unit launches the exomem entry point;"
        MSG="$MSG a unit that invokes a custom wrapper cannot be upgraded by this script."
    else
        MSG="$MSG Install one first: bash scripts/install-service.sh --release"
    fi
    die "$MSG"
fi

SERVICE_ID="$(evermatter_service_id "$UNIT_FILE")" \
    || die "could not resolve the service-manager identity from $UNIT_FILE"
# Decided now, while the unit exists under the names this run read; a move would make the later answer no.
UNIT_IS_DEFAULT=0
! evermatter_unit_is_default "$UNIT_FILE" || UNIT_IS_DEFAULT=1

# The one uv-tool CLI serves the default service. Aligning it to a second
# service's release would split it from the service its hooks talk to.
if [[ "$CLI_SYNC" == "auto" ]] && ! evermatter_unit_is_default "$UNIT_FILE"; then
    echo "CLI sync: $UNIT_FILE is not the default unit; leaving the uv-tool CLI alone."
    CLI_SYNC="never"
fi

# The independent recall canary runs from its own environment, which a worker upgrade never touches.
# Once a release serves, build the canary an environment at that release and move its unit there.
# A host with no canary skips this. A failure only warns: the upgrade stands and the old canary stays.
refresh_recall_canary() {
    local python="$1" release="$2"
    # An installed canary keeps its name; a later release gives a first install the evermatter name.
    [[ -f "$UNIT_DIR/exomem-recall-canary.service" || -f "$UNIT_DIR/evermatter-recall-canary.service" ]] || return 0
    # The host has one canary, and it observes the default service, whichever port it calls.
    if ! evermatter_unit_is_default "$UNIT_FILE"; then
        echo "Recall canary: $UNIT_FILE is not the default unit; leaving the recall canary alone."
        return 0
    fi
    echo "Recall canary: moving it to $release in its own environment..."
    if [[ -x "$python" ]] && (cd "$REPO_ROOT" && "$python" -I -m exomem.canary_systemd upgrade); then
        return 0
    fi
    echo "upgrade: the recall canary was not moved to $release; retry with: cd $(printf '%q' "$REPO_ROOT") && ${UPGRADE_UV:+EVERMATTER_UV=$(printf '%q' "$UPGRADE_UV") }$(printf '%q' "$python") -I -m exomem.canary_systemd upgrade (the doctor's recall.canary check names the observer's release and the serving release)" >&2
}

# The steps a managed switch owes the installation once a release serves: the
# managed-install manifest, the uv-tool CLI, the handoff line and the diarizer
# sidecar. A handoff and a resume both end here, so neither leaves them behind.
managed_post_switch() {
    local result="$1" served port cli_required=0 active_python
    served="$(printf '%s' "$result" | "$VENV_PYTHON" -c \
        'import json,sys; s=json.load(sys.stdin); assert s.get("ok") and s.get("phase")=="ready"; print(s["active"]["version"])')" \
        || die "managed service did not report a verified active release"
    # Only the promoted worker can report the pass caused by this upgrade.
    ! unattended_active || unattended_report_parser_pass
    port="$(evermatter_service_port "$UNIT_FILE")"
    if [[ "$CLI_SYNC" == "always" ]] || { [[ "$CLI_SYNC" == "auto" ]] && evermatter_uv_tool_name >/dev/null; }; then
        cli_required=1
    fi
    evermatter_write_owned_managed_manifest "$UNIT_FILE" "$VENV_PYTHON" "$served" "$PROFILE" "http://127.0.0.1:$port"
    evermatter_sync_uv_cli "${CLI_SYNC}" "$served"
    if [[ "$CLI_SYNC" != "never" ]]; then
        evermatter_verify_visible_clis "$served" "$VENV_PYTHON" "$cli_required"
    fi
    # The handoff record is how the operator sees whether the replacement warmed
    # as a standby and whether the offline migrator ran.
    printf '%s' "$result" | "$VENV_PYTHON" -c 'import json,sys; s=json.load(sys.stdin); h=(s.get("handoff") or (s.get("last_transition") or {}).get("handoff")) or {}; m=h.get("migration") or {}; p=h.get("promotion") or {}; print("Handoff: standby={} migration={}({}) snapshot={} unavailable_ms={}{}".format(h.get("standby","unknown"), m.get("state","unknown"), m.get("reason",""), p.get("snapshot","n/a") + ("(" + p["reason"] + ")" if p.get("reason") else ""), h.get("unavailable_ms","n/a"), "" if h.get("standby") != "discarded" else "; waited on " + str(h.get("waiting")))) if h else None' \
        || echo "Handoff: this supervisor predates the standby sequence"
    UNATT_STORE="$(printf '%s' "$result" | evermatter_store_outcome "$VENV_PYTHON")" || UNATT_STORE=""
    [[ -z "$UNATT_STORE" ]] || echo "Vault: $UNATT_STORE"
    # The diarizer sidecar venv is keyed by the active release's sidecar lock; building it is a
    # no-op when the lock is unchanged. The switch already succeeded, so a failure here is reported.
    # The build runs with the unit's EVERMATTER_STATE_ROOT, so it lands where the service looks.
    # The subshell forces both names through evermatter_export_setting, so the build never inherits an alias beside them.
    { active_python="$(printf '%s' "$result" | "$VENV_PYTHON" -c 'import json,sys; print(json.load(sys.stdin)["active"]["python"])')" \
        && (UNIT_DIARIZE="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_DIARIZE "$VENV_PYTHON")" \
            && UNIT_STATE_ROOT="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_STATE_ROOT "$VENV_PYTHON")" \
            && evermatter_export_setting EVERMATTER_DIARIZE "$UNIT_DIARIZE" \
            && evermatter_export_setting EVERMATTER_STATE_ROOT "$UNIT_STATE_ROOT" \
            && exec "$active_python" -m exomem.diarizer_sidecar --if-enabled); } \
        || echo "Diarizer sidecar: build failed for $served; transcripts carry no speakers until it is rebuilt" >&2
    echo "Managed serving version: $served"
    refresh_recall_canary "$active_python" "$served"
}

# Hold the default unit's installer lock (`<unit>.install.lock`, as install-service.sh and the move to the new
# names take it) until this run exits, so a move cannot rename the unit, runtime or manifest under a managed
# upgrade. The operator lock alone leaves the post-switch steps open. The names were read before the lock, so
# the unit must still exist under them. A unit that is not the default never moves and takes no lock.
managed_hold_unit_names() {
    [[ "$UNIT_IS_DEFAULT" == 1 ]] || return 0
    evermatter_lock_file "$UNIT_FILE.install.lock" MANAGED_UNIT_LOCK_FD \
        || die "another installer, upgrade or name move holds $UNIT_FILE; let it finish, then run the upgrade again"
    [[ -f "$UNIT_FILE" ]] \
        || die "$UNIT_FILE no longer exists: the service was moved to the new names (or back) after this upgrade read them. Nothing changed; run the same upgrade command again"
}

# The options of this run that a follow-up command repeats to reach the same unit, profile and CLI mode.
managed_run_options() {
    evermatter_unit_is_default "$UNIT_FILE" || printf ' --unit-file %q' "$UNIT_FILE"
    [[ "$PROFILE" == "standard" ]] || printf ' --profile %s' "$PROFILE"
    [[ "$CLI_SYNC_REQUESTED" == "auto" ]] || printf ' --cli-sync %s' "$CLI_SYNC_REQUESTED"
}

# Report the supervisor's latest serving or exit proof and the matching recovery step.
managed_failure() {
    local summary="$1" status assessment state advice resume
    resume="bash scripts/upgrade.sh --resume$(managed_run_options)"
    status="$("$VENV_PYTHON" -m exomem.service_upgrade --runtime-dir "$RUNTIME_DIR" --status 2>/dev/null)" || status=""
    if assessment="$(printf '%s' "$status" | "$VENV_PYTHON" -c '
import json, sys
status = json.load(sys.stdin)
phase = status.get("phase")
pending = status.get("pending") or {}
last = status.get("last_transition") or {}
waited = (last.get("handoff") or {}).get("background_work") if not last.get("ok") else None
if phase == "ready" and isinstance(waited, dict):
    # The supervisor held background work back for its whole wait and changed nothing.
    print("deferred")
    names = [name for name in waited.get("holders") or [] if isinstance(name, str)]
    seconds = waited.get("waited_s")
    print("the serving worker kept background work{} running for {}; the current worker is still serving".format(
        " (" + ", ".join(names) + ")" if names else "",
        f"{seconds}s" if isinstance(seconds, (int, float)) else "an unmeasured time"))
elif phase == "ready":
    print("serving")
    drain = (last.get("handoff") or {}).get("drain") or {} if not last.get("ok") else {}
    holders = [holder for holder in drain.get("holders") or [] if isinstance(holder, dict)]
    held = ""
    if holders:
        held = " (the drain was held by {} for {}s)".format(holders[0].get("call", "unknown"), holders[0].get("age_s", "unknown"))
    if status.get("upgrade_blocker"):
        held += "; the supervisor is older than the vault'"'"'s state, so run bash scripts/upgrade.sh --unattended (it restarts the unit once to refresh the launcher) or --refresh-launcher"
    print("the current worker is still serving; retry the upgrade" + held)
elif phase == "recovery-required":
    exit_proven = (pending.get("phase") == "failed" and pending.get("owned_exit_proven") is True
                   and status.get("worker_pid") == 0)
    print("stopped" if exit_proven else "unknown")
    step = pending.get("failed_step")
    stopped = "the old worker is stopped" + (
        " after the {} step failed".format(step) if step else " (this supervisor records no failed step)")
    if not exit_proven:
        stopped = "the supervisor could not prove exit of the worker and its owned descendants"
        if step:
            stopped += " after the {} step failed".format(step)
        stopped += ("; inspect --status and confirm the worker and its owned descendants exited before "
                    "recovery, leaving any retained standby running")
    last = status.get("last_transition") or {}
    handoff = {} if last.get("ok") else last.get("handoff") or {}
    # `timed_out` and `unsafe` are the outcome values the supervisor records for the collections migrator.
    outcome = ((handoff.get("migration") or {}).get("collections") or {}).get("outcome")
    if outcome == "timed_out":
        print("{}: the supervisor stopped the collections migrator at its time limit. Wait for the writer "
              "lease time-to-live (30 s by default), then run: {}".format(
                  stopped, sys.argv[1]))
    elif outcome == "unsafe":
        print("{}: the collections migrator left the store unsafe to serve. If the state directory of the "
              "vault holds no collections.sqlite, rename the most recently modified "
              "collections.sqlite.superseded-<suffix> there back to collections.sqlite, as "
              "docs/managed-service-upgrades.md describes under \"A migrator that timed out or left the "
              "store unsafe\"; then run: {}".format(stopped, sys.argv[1]))
    elif ((handoff.get("vault_store") or {}).get("state") or ("requested" if pending.get("store_migration") else None)
          ) in ("migrated", "requested", "unknown"):
        # A supervisor that died in the move left no handoff, only the pending record that the move began.
        # The move can have committed, and a resume alone starts the worker on the store again.
        print("{}, and the vault can be in the store already; fix the cause, then run: {}. If the worker still does "
              "not start, first go back to files with {} -m evermatter store-mode rollback --apply, as "
              "docs/managed-service-upgrades.md describes under \"When no worker starts after the move\"; then run: "
              "{}".format(stopped, sys.argv[1], (pending.get("target") or {}).get("python") or "python", sys.argv[1]))
    else:
        print("{}; fix the cause, then run: {}".format(stopped, sys.argv[1]))
else:
    print("unknown")
    print("the service reports phase {}; inspect --status before acting".format(phase))
' "$resume" 2>/dev/null)"; then
        state="${assessment%%$'\n'*}"
        advice="${assessment#*$'\n'}"
    else
        state=unknown
        advice="could not read --status; inspect it with: $VENV_PYTHON -m exomem.service_upgrade --runtime-dir $RUNTIME_DIR --status"
    fi
    if [[ "$state" == deferred ]]; then
        ! unattended_active || unattended_defer "$advice" serving
        state=serving
    fi
    if unattended_active; then
        unattended_outcome "$state" "$advice"
    fi
    die "$summary; $advice"
}

managed_change_operator() (
    local protocol
    evermatter_assert_no_launcher_recovery "$VENV_PYTHON" "$RUNTIME_DIR" \
        || die "finish the launcher refresh with: $(unattended_resume_command)"
    protocol="$("$VENV_PYTHON" -I "$EXOMEM_MANAGED_STOP_TOOL" capability)" || return 1
    # An operator leaves out the staging steps that it predates: a Python with a fixed SQLite, or the read engine.
    # The newest of these steps answers for all of them.
    if [[ "$protocol" == supported ]] && ! "$VENV_PYTHON" -I -c 'import exomem.read_engine_install' 2>/dev/null; then
        protocol=legacy
    fi
    cd "$REPO_ROOT" || return 1
    case "$protocol" in
        supported) exec "$VENV_PYTHON" -m exomem.service_upgrade "$@" ;;
        legacy)
            # Let the current operator take the lock before it checks the serving
            # artifact. The old launcher still owns the supervisor and its socket.
            exec "$VENV_PYTHON" -I -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("exomem.service_upgrade", run_name="__main__")
' "$REPO_ROOT/src" "$@"
            ;;
        *) echo "refresh the launcher to get the supported stop protocol" >&2; return 1 ;;
    esac
)

# The supervisor acknowledges a resume at once and runs it in the background;
# its outcome appears later in --status under this transition's id. The
# supervisor bounds the transition, and a lost status read ends the wait.
managed_resume() {
    local ack transition status state
    ack="$(managed_change_operator --runtime-dir "$RUNTIME_DIR" --resume)" || return 1
    transition="$(printf '%s' "$ack" | "$VENV_PYTHON" -c 'import json,sys; a=json.load(sys.stdin); print(a["transition"]) if a.get("accepted") and a.get("transition") else sys.exit("the supervisor refused the resume: " + str(a.get("error", "no reason given")))')" \
        || return 1
    echo "Resuming the recorded transition on $SERVICE_ID..." >&2
    while :; do
        status="$("$VENV_PYTHON" -m exomem.service_upgrade --runtime-dir "$RUNTIME_DIR" --status)" || return 1
        state="$(printf '%s' "$status" | "$VENV_PYTHON" -c '
import json, sys
status, transition = json.load(sys.stdin), sys.argv[1]
recorded = status.get("last_transition")
if isinstance(recorded, dict) and recorded.get("transition") == transition:
    if recorded.get("ok") and status.get("phase") == "ready":
        print("done")
    else:
        print("resume failed: " + str(recorded.get("error", "no reason given")), file=sys.stderr)
        print("failed")
elif status.get("transition") == transition and recorded is None:
    print("running")
else:
    print("the supervisor no longer reports this transition", file=sys.stderr)
    print("lost")
' "$transition")" || return 1
        case "$state" in
            running) sleep 1 ;;
            done) printf '%s' "$status"; return 0 ;;
            *) return 1 ;;
        esac
    done
}

if [[ "$RESUME" == 1 ]] && ! evermatter_service_is_managed "$UNIT_FILE"; then
    die "--resume finishes a managed transition; $UNIT_FILE is not managed, so use --resume-stopped-transition"
fi

if evermatter_service_is_managed "$UNIT_FILE"; then
    [[ "$OS" == "Linux" ]] || die "managed upgrades are supported only on Linux/WSL"
    [[ "$RESUME_STOPPED_TRANSITION" == 0 || "$REFRESH_LAUNCHER" == 1 ]] \
        || die "managed recovery uses bash scripts/upgrade.sh --resume"
    [[ -z "$VAULT" ]] || die "managed upgrades use the installed service environment; --vault is unavailable"
    VENV_PYTHON="$(evermatter_service_python "$UNIT_FILE" || true)"
    [[ -n "$VENV_PYTHON" && -x "$VENV_PYTHON" ]] \
        || die "could not resolve the managed launcher interpreter from $UNIT_FILE"
    UNATT_HELPER="$VENV_PYTHON"
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        UNATT_HELPER=unattended_bootstrap_python
    fi
    RUNTIME_DIR="$(evermatter_managed_runtime_dir "$UNIT_FILE" "$UNATT_HELPER")"
    [[ -n "$RUNTIME_DIR" ]] || die "could not resolve the managed runtime directory from $UNIT_FILE"
    managed_hold_unit_names
    if [[ "$RESUME" == 1 ]]; then
        RESULT="$(managed_resume)" || managed_failure "managed resume did not complete"
        managed_post_switch "$RESULT"
        exit 0
    fi
    if [[ "$UNATTENDED" == 1 || "$REFRESH_LAUNCHER" == 1 ]]; then
        [[ "$RESUME_STOPPED_TRANSITION" == 1 ]] || unattended_refuse_after_stop
        [[ "${EVERMATTER_UNATTENDED_RUN:-}" == "$SERVICE_ID" ]] || unattended_in_transient_unit "${ORIGINAL_ARGS[@]}"
        unattended_load_index_settings
        unattended_run
        [[ "$UNATT_STOP_SUPERSEDED" == 0 ]] || exit 0
        # `--refresh-launcher` alone refreshes and stages nothing: after a worker rollback, a handoff here would
        # install the rolled-back release again. `--unattended`, or a release the caller names, goes on.
        if [[ "$UNATTENDED" == 0 && -z "$PACKAGE_VERSION" ]]; then
            echo "Launcher refresh complete; no release was staged. Pass --package-version to stage one."
            managed_blocker_notice
            unattended_complete "the launcher was refreshed on request; no release was staged"
            exit 0
        fi
        # While the handoff is in flight, only its result says what serves. A run that dies here knows neither.
        unattended_outcome unknown
        unattended_step stage_and_handoff
    fi
    MANAGED_ARGS=(--runtime-dir "$RUNTIME_DIR" --profile "$PROFILE")
    [[ -z "$PACKAGE_VERSION" ]] || MANAGED_ARGS+=(--package-version "$PACKAGE_VERSION")
    [[ "$DECLINE_STORE_MIGRATION" == 0 ]] || MANAGED_ARGS+=(--decline-store-migration)
    echo "Staging a managed release while $SERVICE_ID serves..."
    RESULT="$(managed_change_operator "${MANAGED_ARGS[@]}")" \
        || managed_failure "managed worker upgrade failed"
    # A retention skip or failure repeats on every upgrade unless someone sees it.
    printf '%s' "$RESULT" | "$VENV_PYTHON" -c 'import json,sys; r=json.load(sys.stdin).get("release_retention"); print("Release retention: removed {} freed_bytes {}{} failures {} skipped {}".format(len(r["removed"]), "at_least " if r.get("bytes_freed_is_lower_bound") else "", r["bytes_freed"], len(r["failures"]), r["skipped"] or "no")) if r else print("Release retention: this operator predates release retention")' || true
    # The new release serves from here on. A step that fails below must not report the unit as unchanged.
    if unattended_active; then
        unattended_outcome serving_new_release
        unattended_step post_switch
    fi
    managed_post_switch "$RESULT"
    managed_blocker_notice
    ! unattended_active || unattended_complete
    exit 0
fi
[[ "$UNATTENDED" == 0 && "$REFRESH_LAUNCHER" == 0 ]] \
    || die "--unattended and --refresh-launcher refresh a managed launcher; $UNIT_FILE is not managed"
[[ "$PROFILE" != "onnx" ]] || die "onnx profile is available only for managed Linux upgrades"

# --- Locate the venv the service ACTUALLY runs ----------------------------------
# The rendered unit is the source of truth here, the same role the NSSM registry
# plays on Windows: the service root is wherever --service-root said at install
# time, which is not derivable from the repo layout.
VENV_PYTHON="$(evermatter_service_python "$UNIT_FILE" || true)"
[[ -n "$VENV_PYTHON" && -x "$VENV_PYTHON" ]] || die "could not resolve the service interpreter from $UNIT_FILE (got: '${VENV_PYTHON:-}')"
PORT="$(evermatter_service_port "$UNIT_FILE")"

BEFORE="$(evermatter_installed_version "$VENV_PYTHON" || echo "")"
echo "Service '$SERVICE_ID'"
echo "  venv:      $VENV_PYTHON"
echo "  installed: ${BEFORE:-unknown}"
echo "  repo:      $(evermatter_repo_version "$REPO_ROOT")"

# Resolve every authority before entering the stop window. No state mutation or
# package replacement has happened yet.
# The unit's own environment names its vault. The checkout's .env and the
# shell describe the default service, so a second service never falls back to
# them: that would migrate and doctor the wrong vault.
[[ -z "$VAULT" ]] && VAULT="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_VAULT_PATH "$VENV_PYTHON")"
if [[ -z "$VAULT" ]]; then
    evermatter_unit_is_default "$UNIT_FILE" \
        || die "no vault in $UNIT_FILE or its EnvironmentFile; pass --vault for a service that is not the default unit"
    VAULT="$(evermatter_dotenv_value "$REPO_ROOT" EVERMATTER_VAULT_PATH)"
fi
[[ -z "$VAULT" ]] && VAULT="$(evermatter_process_setting EVERMATTER_VAULT_PATH)"
[[ -n "$VAULT" ]] || die "no vault resolved; pass --vault or set EVERMATTER_VAULT_PATH"

DOTENV_STATE_ROOT="$(evermatter_dotenv_value "$REPO_ROOT" EVERMATTER_STATE_ROOT)"
PROCESS_STATE_ROOT="$(evermatter_process_setting EVERMATTER_STATE_ROOT)"
evermatter_refuse_hosted_state_root_conflicts "$REPO_ROOT/.env"
PREFERRED_STATE_ROOT="${PROCESS_STATE_ROOT:-${DOTENV_STATE_ROOT:-$(evermatter_platform_state_root)}}"
MANAGED_STATE_ROOT="$(evermatter_select_service_state_root \
    "$UNIT_FILE" "$VENV_PYTHON" "$PREFERRED_STATE_ROOT")" \
    || die "could not select the existing service state-root binding"
BINDING_PATH="$(evermatter_service_binding_path "$UNIT_FILE" "$VENV_PYTHON")" \
    || die "could not resolve the selected service binding path"
TRANSITION_RECEIPT="$(evermatter_transition_receipt_path "$SERVICE_ID")" \
    || die "could not resolve an outside-vault transition receipt path"

WORKER_BEFORE="$(evermatter_service_worker_pid "$SERVICE_ID")"
WORKER_AFTER=0
RESUMING=0
if [[ "$WORKER_BEFORE" =~ ^[1-9][0-9]*$ ]]; then
    LISTENER_PIDS_BEFORE="$(evermatter_listener_pids "$PORT")" \
        || die "could not capture the full configured listener pid set"
elif [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
    evermatter_assert_stopped_resume_authority \
        "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" \
        || die "could not prove the stopped transition safe to resume"
    WORKER_BEFORE="$(evermatter_transition_receipt_field \
        "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" worker_pid)"
    RESUMING=1
else
    die "service must be running with a capturable worker for first entry; use --resume-stopped-transition only after a failed transition left it proven stopped"
fi

evermatter_fetch_service_python "$VENV_PYTHON" || SERVICE_PYTHON_STATUS=$?

TRANSITION_BEGAN=0
TRANSITION_SUCCEEDED=0
cleanup_transition() {
    local status=$?
    trap - EXIT
    if [[ "$TRANSITION_BEGAN" == 1 && "$TRANSITION_SUCCEEDED" == 0 ]]; then
        local observed proof_ok=1
        observed="$(evermatter_service_worker_pid "$SERVICE_ID")"
        if [[ "$observed" =~ ^[1-9][0-9]*$ && "$observed" != "$WORKER_BEFORE" ]]; then
            WORKER_AFTER="$observed"
        fi
        evermatter_publish_failed_transition_receipt \
            "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
            "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" "$WORKER_AFTER" \
            >/dev/null 2>&1 || proof_ok=0
        evermatter_stop_service "$SERVICE_ID" >/dev/null 2>&1 || proof_ok=0
        evermatter_assert_stopped_resume_authority \
            "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
            "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || proof_ok=0
        if [[ "$proof_ok" == 1 ]]; then
            echo "upgrade: state-root transition failed; service remains stopped." >&2
        else
            echo "upgrade: state-root transition failed and the stopped state could not be proven; the retained receipt blocks resume." >&2
        fi
    fi
    exit "$status"
}
trap cleanup_transition EXIT

# --- STATE-ROOT MAIN TRANSITION: stop/prove/install/migrate/doctor/start -------
if [[ "$RESUMING" == 0 ]]; then
    evermatter_create_transition_receipt \
        "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" "$PORT" "$WORKER_BEFORE" \
        "$LISTENER_PIDS_BEFORE"
fi
TRANSITION_BEGAN=1
if [[ "$RESUMING" == 1 ]]; then
    evermatter_assert_stopped_resume_authority \
        "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT"
else
    echo "Stopping $SERVICE_ID and proving worker $WORKER_BEFORE is gone..."
    evermatter_stop_service "$SERVICE_ID"
    CAPTURED_PIDS="$(evermatter_transition_receipt_field \
        "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" proof_pids)"
    evermatter_assert_service_stopped "$CAPTURED_PIDS" "$PORT" "$SERVICE_ID"
fi
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" stopped
MANAGED_STATE_ROOT="$(evermatter_bind_service_state_root \
    "$UNIT_FILE" "$VENV_PYTHON" "$MANAGED_STATE_ROOT")"
evermatter_export_setting EVERMATTER_STATE_ROOT "$MANAGED_STATE_ROOT"
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" bound

# --- Upgrade while the service remains stopped ---------------------------------
# Extras mirror install-service.sh, including the Apple-Silicon Metal path.
ARCH="$(uname -m)"
case "$PROFILE" in
    lean)     EXTRAS="" ;;
    hybrid)   EXTRAS="embeddings" ;;
    standard) EXTRAS="embeddings,media,link" ;;
    media)    EXTRAS="embeddings,media,vision,diarization,ocr-second-reader,link" ;;
esac
if [[ "$OS" == "Darwin" && "$ARCH" == "arm64" && -n "$EXTRAS" && "$PROFILE" != "hybrid" ]]; then
    EXTRAS="$EXTRAS,media-mlx"
fi
REQUIREMENT="exomem"
[[ -n "$EXTRAS" ]] && REQUIREMENT="exomem[$EXTRAS]"
[[ -n "$PACKAGE_VERSION" ]] && REQUIREMENT="$REQUIREMENT==$PACKAGE_VERSION"

command -v uv >/dev/null 2>&1 || die "uv not found on PATH"

# Resolve and SHOW the target before installing, so "installed:/repo:/target:"
# makes a no-op visible at a glance instead of only in hindsight.
TARGET="$(evermatter_resolve_target_version "$VENV_PYTHON" "$REQUIREMENT" "$BEFORE" || echo "")"
# A pin stays assertable even when the resolve could not run at all.
[[ -z "$TARGET" && -n "$PACKAGE_VERSION" ]] && TARGET="$PACKAGE_VERSION"
echo "  target:    ${TARGET:-unresolved}"

[[ "$SERVICE_PYTHON_STATUS" != 1 ]] || evermatter_move_service_venv "$VENV_PYTHON"
echo "Installing $REQUIREMENT into the service venv..."
uv pip install --upgrade --refresh-package exomem --python "$VENV_PYTHON" "$REQUIREMENT" --compile-bytecode

# No CUDA repair here, unlike the Windows path: PyPI's Linux torch wheels are
# already CUDA-enabled, and macOS uses Metal/MPS. The Windows-only repair exists
# because `uv pip` ignores [tool.uv.sources] and pulls a CPU-only wheel there.

AFTER="$(evermatter_installed_version "$VENV_PYTHON" || echo "")"
echo "Installed version: ${BEFORE:-unknown} -> ${AFTER:-unknown}"
# That line is the receipt, not the check. Reading it as the check is what let a
# silent no-op deploy through on the Windows path (#578).
evermatter_assert_install_applied "$REQUIREMENT" "$BEFORE" "$AFTER" "$TARGET" \
    || die "the target package was not installed; the service remains stopped."
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" installed

# --- Explicit offline migration and target-interpreter doctor -------------------
echo "Offline state migration..."
"$VENV_PYTHON" -m exomem maintain --vault "$VAULT" \
    --migrate-state --offline --json
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" migrated

echo "Preflight: evermatter doctor --profile $PROFILE..."
DOCTOR_EXTRA=()
# The host's one recall canary observes only the default unit; its failure is not this unit's.
# A pinned older target predates the option, and its doctor refuses an unknown one.
if ! evermatter_unit_is_default "$UNIT_FILE"; then
    DOCTOR_HELP="$("$VENV_PYTHON" -m exomem doctor --help 2>/dev/null || true)"
    [[ "$DOCTOR_HELP" != *--canary-observes-another-service* ]] \
        || DOCTOR_EXTRA+=(--canary-observes-another-service)
fi
# The ${a[@]+...} form keeps an empty array valid under set -u in macOS bash 3.2.
if ! "$VENV_PYTHON" -m exomem doctor --profile "$PROFILE" --vault "$VAULT" ${DOCTOR_EXTRA[@]+"${DOCTOR_EXTRA[@]}"}; then
    die "doctor preflight failed for profile '$PROFILE'; the target is installed and the service remains stopped"
fi
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" doctor-passed

# --- Start target and prove a new live worker ------------------------------------
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" starting
echo "Starting $SERVICE_ID..."
evermatter_start_service "$UNIT_FILE" "$SERVICE_ID"
WORKER_AFTER="$(evermatter_wait_worker_pid 60 "$SERVICE_ID")" \
    || die "service started without an observable worker pid"
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" starting "$WORKER_AFTER"
evermatter_assert_service_restarted "$WORKER_BEFORE" "$WORKER_AFTER"
evermatter_assert_listener_owned_by_worker "$PORT" "$WORKER_AFTER"

# --- Verify what is actually serving ------------------------------------------------
# The point of the whole script: assert the LIVE process reports the version we
# just installed. A restart that silently came back on the old code is the failure
# mode this exists to catch.
HEALTH="http://127.0.0.1:$PORT/health"
SERVED=""
for _ in $(seq 1 45); do
    BODY="$(curl -fsS --max-time 5 "$HEALTH" 2>/dev/null || true)"
    if [[ -n "$BODY" ]]; then
        SERVED="$(printf '%s' "$BODY" | sed -n 's|.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*|\1|p')"
        [[ -n "$SERVED" ]] && break
    fi
    sleep 2      # startup loads embedding/media models before binding
done

[[ -n "$SERVED" ]] || die "service restarted but $HEALTH never answered. Check the service logs."

echo "Serving version: $SERVED (from $HEALTH)"
if [[ -n "$AFTER" && "$SERVED" != "$AFTER" ]]; then
    die "version mismatch: installed '$AFTER' but the live service reports '$SERVED'. Something else is bound to $PORT, or the restart did not take."
fi
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" started

# The verified live process is the release authority.  Keep the daily CLI lean:
# align its Evermatter release, not the service's optional ML/media dependency set.
CLI_REQUIRED=0
if [[ "$CLI_SYNC" == "always" ]] || { [[ "$CLI_SYNC" == "auto" ]] && evermatter_uv_tool_name >/dev/null; }; then
    CLI_REQUIRED=1
fi
evermatter_write_owned_managed_manifest \
    "$UNIT_FILE" "$VENV_PYTHON" "$SERVED" "$PROFILE" "http://127.0.0.1:$PORT" "$VAULT"
evermatter_sync_uv_cli "$CLI_SYNC" "$SERVED"
if [[ "$CLI_SYNC" != "never" ]]; then
    evermatter_verify_visible_clis "$SERVED" "$VENV_PYTHON" "$CLI_REQUIRED"
fi

READY="$(curl -fsS --max-time 10 "http://127.0.0.1:$PORT/health/ready" 2>/dev/null || true)"
[[ -n "$READY" ]] && echo "Readiness: $READY"
evermatter_update_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" accepted
evermatter_clear_transition_receipt \
    "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
    "$MANAGED_STATE_ROOT" "$VAULT" "$PORT"
TRANSITION_SUCCEEDED=1
# This unit has no launcher that starts an engine, so the fetch waits until the service is back.
evermatter_add_read_engine "$VENV_PYTHON"
refresh_recall_canary "$VENV_PYTHON" "$SERVED"
