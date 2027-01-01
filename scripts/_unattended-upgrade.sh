#!/usr/bin/env bash
# Release boundary: every module name here stays `exomem`; runs the installed launcher or worker interpreter, which can be a release from before the rename; the D5 removal review flips it.
# The unattended launcher refresh behind `scripts/upgrade.sh --unattended` and `--refresh-launcher`.
#
# Sourced by upgrade.sh after _service-common.sh; it defines functions and the run's state. The functions read
# the globals that upgrade.sh sets before a managed run (SERVICE_ID, UNIT_FILE, VENV_PYTHON, RUNTIME_DIR, PROFILE,
# REPO_ROOT, SCRIPT_DIR, PACKAGE_VERSION, UNATTENDED, REFRESH_LAUNCHER, RESUME_STOPPED_TRANSITION) and call its
# `die`, `managed_run_options` and `managed_failure`, so it is not a command of its own.

# --- Unattended launcher refresh (D1 to D8 of openspec change unattended-managed-installs) -------
# The supervisor runs from the launcher venv, which a worker upgrade never replaces. `--unattended`
# refreshes that venv to the serving release when a trigger says the supervisor has drifted, and
# `--refresh-launcher` does it on request. Either runs as a transient user unit, so a closed terminal
# cannot end it between the stop and the start. Every outcome that needs the operator leaves a report.

# Waits, in seconds. The environment names exist so a test can shrink them; none is a setting to tune.
# Operators set these under EXOMEM_ before the rename; the shell has no setting aliases, so it reads both.
UNATTENDED_POLL="${EVERMATTER_UNATTENDED_POLL:-${EXOMEM_UNATTENDED_POLL:-2}}"                    # between reads while a wait runs
UNATTENDED_QUIET_READS="${EVERMATTER_UNATTENDED_QUIET_READS:-${EXOMEM_UNATTENDED_QUIET_READS:-5}}"      # consecutive quiet status reads the stop needs
UNATTENDED_QUIET_INTERVAL="${EVERMATTER_UNATTENDED_QUIET_INTERVAL:-${EXOMEM_UNATTENDED_QUIET_INTERVAL:-2}}"
UNATTENDED_QUIET_WINDOW="${EVERMATTER_UNATTENDED_QUIET_WINDOW:-${EXOMEM_UNATTENDED_QUIET_WINDOW:-60}}"   # the longest the check waits for them
UNATTENDED_TERM_WAIT="${EVERMATTER_UNATTENDED_TERM_WAIT:-${EXOMEM_UNATTENDED_TERM_WAIT:-30}}"         # for the supervisor's graceful shutdown
# How long to wait, after the lexical repair, for a worker that predates the matrix-warm readiness field.
# MUST be sized from a large-vault rehearsal (tasks 5.2 and 5.3 of unattended-managed-installs): the
# matrix load measured on a large vault, plus margin. 120 is a floor taken from no measurement.
UNATTENDED_SETTLE="${EVERMATTER_UNATTENDED_SETTLE:-${EXOMEM_UNATTENDED_SETTLE:-120}}"
# The lexical repair phases in which no full repair runs. runtime_readiness._LEXICAL_REPAIR_PHASES holds every
# phase, and tests/test_unattended_install.py fails when one named here is not among them. Any other phase
# counts as a running full repair, so a phase added later makes a run wait or refuse, never stop mid-repair.
UNATTENDED_NO_FULL_REPAIR_PHASES="idle targeted"

# The run's state. Only this file changes it; upgrade.sh reads and changes it through the functions below.
UNATT_RECORD_NAME=unattended-rollback.txt
UNATT_IMAGE_NAME=launcher-rollback
UNATT_RESERVE_NAME=launcher-recovery-space
UNATT_VERSION_HEADER='# launcher-version: '
UNATT_IMAGE_HEADER='# launcher-image: '
UNATT_DIGEST_HEADER='# launcher-digest: '   # a verified forward launcher's installed digest, appended to the record (D4c)
UNATT_SCRATCH_TEMPLATE=unattended.XXXXXX   # the run's scratch directory; prepare reclaims abandoned ones by this name
UNATT_OWNS_RESERVE=0
UNATT_ACTIVE=0             # 1 inside an unattended run, where a death is a stop-and-report outcome (unattended_exit)
UNATT_DETAIL=""            # what went wrong, for the report
UNATT_STORE=""             # what the upgrade did with the vault's files and store, in plain words
UNATT_COPY_NOTE=""         # a launcher copy retired without a matching digest, for every report of the run (D4c)
UNATT_RESTORE_CHANGED=0    # 1 after resume stopped a replacement whose launcher matches no recorded digest (D4c)
UNATT_SUPERSEDE_FAILURE=""  # why a resume could not supersede a verified replacement, when it is not the replacement itself
UNATT_STEP=""              # the step the run is in
UNATT_STOP_HOLD=""         # the background work that outlasted the stop's wait, in the tool's words (unattended_drain_stop)
UNATT_UNIT_STATE="unchanged"   # unchanged, serving, serving_new_release, stopped or unknown
UNATT_NEXT=""              # the operator's next step; empty takes the default of unattended_report
UNATT_DEFERRED=0           # 1 when the run waited for a busy service and changed nothing (unattended_defer)
UNATT_DEFERRED_SINCE=""    # when the deferrals in a row began, carried from the previous report so doctor can age them
# The exit status of a deferred run, here and from the caller's `upgrade.sh --unattended`: EX_TEMPFAIL.
UNATTENDED_DEFER_STATUS=75

# Whether a lexical repair phase is a running full repair.
unattended_full_repair() {
    [[ " $UNATTENDED_NO_FULL_REPAIR_PHASES " != *" $1 "* ]]
}

unattended_active() {
    [[ "$UNATT_ACTIVE" == 1 ]]
}

# Record what went wrong, for the report.
unattended_detail() {
    UNATT_DETAIL="$1"
}

# Name the step the run is in. The running report follows it, so a run that was killed names the step it reached.
unattended_step() {
    UNATT_STEP="$1"
    unattended_report running || true
}

# Record what a failure left: the unit's state and, when the default does not fit, the operator's next step.
unattended_outcome() {
    UNATT_UNIT_STATE="$1"
    UNATT_NEXT="${2:-}"
}

# The transient unit takes its prefix from the installed-unit decision (SERVICE_NAME), so a moved or new install
# runs `evermatter-unattended-upgrade-<id>` and an unmoved one keeps `exomem-unattended-upgrade-<id>`.
unattended_unit_name() {
    unattended_unit_name_for "$SERVICE_NAME" "$SERVICE_ID"
}

unattended_unit_name_for() {
    printf '%s-unattended-upgrade-%s.service\n' "$1" "${2//[^A-Za-z0-9_.-]/-}"
}

# The run units of this install on both sides of a move to the new names, this run's own name among them. A move
# renames the default unit with its prefix (exomem.service to evermatter.service), so its id changes too; a unit
# that is not the default never moves and keeps its id. The two prefixes are the product's old and new names.
unattended_unit_names_across_move() {
    local prefix id
    for prefix in exomem evermatter; do
        id="$SERVICE_ID"
        [[ "$UNIT_IS_DEFAULT" != 1 ]] || id="$prefix"
        unattended_unit_name_for "$prefix" "$id"
    done
}

managed_status() {
    "$UNATT_HELPER" -m exomem.service_upgrade --runtime-dir "$RUNTIME_DIR" --status
}

unattended_bootstrap_python() {
    # Before validating a stopped rollback, run only the base interpreter and standard library.
    "$VENV_PYTHON" -I -S -B "$@"
}

unattended_worker_python() {
    # The user manager can pass the launcher's import paths to the independent worker.
    "$ACTIVE_PYTHON" -I -B "$@"
}

# Read one value out of a JSON document with a python expression over `s`. The expressions are this
# script's own literals.
json_get() {
    local document="$1" expression="$2"
    shift 2
    printf '%s' "$document" | "$UNATT_HELPER" -c "import json,sys; s=json.load(sys.stdin); $expression" "$@"
}

# The command that finishes a refresh that left the unit stopped, with this run's own options. A second
# `--unattended` cannot finish it: the stopped supervisor answers no status.
unattended_resume_command() {
    printf 'bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition%s' "$(managed_run_options)"
    [[ -z "$PACKAGE_VERSION" ]] || printf ' --package-version %s' "$PACKAGE_VERSION"
}

# Hold fresh entry while an earlier stop still needs recovery. This runs before the transient unit
# and keeps the previous report so doctor can show the same resume advice.
unattended_refuse_after_stop() {
    local receipt binding state_root vault port record phase forward_install captured_boot
    receipt="$(evermatter_launcher_receipt_path "$UNATT_HELPER" "$RUNTIME_DIR")" \
        || die "could not resolve launcher recovery in the managed runtime"
    if [[ -e "$receipt" || -L "$receipt" ]]; then
        if evermatter_service_is_stopped "$SERVICE_ID"; then
            evermatter_print_unattended_report "$UNATT_HELPER" "$RUNTIME_DIR" >&2 || true
            die "an earlier launcher refresh left $SERVICE_ID stopped; finish it with: $(unattended_resume_command)"
        fi
        die "finish recovering the interrupted refresh with: $(unattended_resume_command)"
    fi
    receipt="$(evermatter_transition_receipt_path "$SERVICE_ID")" || return 0
    [[ -e "$receipt" ]] || return 0
    if ! evermatter_service_is_stopped "$SERVICE_ID"; then
        binding="$(evermatter_service_binding_path "$UNIT_FILE" "$UNATT_HELPER")" || return 0
        state_root="$(evermatter_select_service_state_root "$UNIT_FILE" "$UNATT_HELPER" "")" || return 0
        vault="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_VAULT_PATH "$UNATT_HELPER")" || return 0
        port="$(evermatter_service_port "$UNIT_FILE")" || return 0
        record="$(evermatter_verify_transition_receipt "$UNATT_HELPER" "$receipt" "$SERVICE_ID" "$binding" \
            "$state_root" "$vault" "$port" 2>/dev/null)" || return 0
        read -r phase forward_install captured_boot < <(json_get "$record" 'print(s["phase"], "forward_install" in s, s.get("captured_boot", ""))')
        if [[ "$phase" == superseded || "$forward_install" == True ]] \
            || { unattended_post_stop_phase "$phase" && unattended_is_previous_boot "$captured_boot"; }; then
            die "finish recovering the interrupted refresh with: $(unattended_resume_command)"
        fi
        return 0
    fi
    evermatter_print_unattended_report "$UNATT_HELPER" "$RUNTIME_DIR" >&2 || true
    die "an earlier launcher refresh left $SERVICE_ID stopped (receipt: $receipt); this run changed nothing and kept its report. Correct the cause, then finish that refresh with: $(unattended_resume_command)"
}

# uv's index settings, as one private file of `export` lines that bash reads back exactly. Prints its path, or
# nothing when none is set.
unattended_write_index_settings() {
    local name file="" directory="${XDG_RUNTIME_DIR:-}"
    [[ -n "$directory" && -d "$directory" ]] || directory="$RUNTIME_DIR"
    # Every uv setting that names where packages come from, with the per-index credentials uv reads.
    for name in UV_DEFAULT_INDEX UV_INDEX UV_INDEX_URL UV_EXTRA_INDEX_URL UV_FIND_LINKS UV_NO_INDEX UV_CONFIG_FILE \
        $(compgen -e | grep -E '^UV_INDEX_[A-Z0-9_]+_(USERNAME|PASSWORD)$' || true); do
        [[ -n "${!name+x}" ]] || continue
        if [[ -z "$file" ]]; then
            file="$(umask 077 && mktemp "$directory/evermatter-unattended-index.XXXXXX")" || return 1
        fi
        printf 'export %s=%q\n' "$name" "${!name}" >>"$file" || { rm -f -- "$file"; return 1; }
    done
    printf '%s' "$file"
}

# In the transient unit: take the forwarded index settings and delete their file. Reads only a regular file
# that this user owns and nobody else can read, since bash runs what it reads.
unattended_load_index_settings() {
    local file="${EVERMATTER_UNATTENDED_INDEX_FILE:-}"
    unset EVERMATTER_UNATTENDED_INDEX_FILE
    [[ -n "$file" ]] || return 0
    if [[ -f "$file" && ! -L "$file" && -O "$file" && "$(stat -c %a -- "$file")" == 600 ]]; then
        # shellcheck source=/dev/null
        source "$file"
        rm -f -- "$file"
    else
        rm -f -- "$file"
        die "the package index settings at $file are not a private file of this user; run the upgrade again"
    fi
}

# Re-execute this script as a transient user unit, with the arguments given here, and wait for it. No
# --collect, so a failed run stays a failed unit until the next run resets it. No --pipe, so a caller that
# ends leaves the run going.
unattended_in_transient_unit() {
    local unit name state empty=0 setenv=() outcome backup_config caller_directory index_file
    unit="$(unattended_unit_name)"
    command -v systemd-run >/dev/null 2>&1 || die "systemd-run not found; the unattended install needs a systemd user manager"
    # A run that started before a move to the new names (or its undo) still runs under the other side's names.
    for name in $(unattended_unit_names_across_move); do
        if systemctl --user is-active --quiet "$name"; then
            die "an unattended install is already running as $name; follow it with: journalctl --user -u $name -f"
        fi
    done
    systemctl --user reset-failed "$unit" 2>/dev/null || true
    caller_directory="$(pwd -P)"
    backup_config="$(evermatter_process_setting EVERMATTER_VAULT_BACKUP_CONFIG)"
    if [[ -n "$backup_config" && "$backup_config" != /* ]]; then
        backup_config="$caller_directory/$backup_config"
    fi
    setenv=(--setenv="EVERMATTER_UNATTENDED_RUN=$SERVICE_ID" --setenv="EVERMATTER_VAULT_BACKUP_CONFIG=$backup_config")
    # The user manager's environment is not this shell's. Forward what the run reads from it.
    for name in PATH HOME XDG_CONFIG_HOME XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME XDG_RUNTIME_DIR \
        XDG_BIN_HOME UV_CACHE_DIR UV_TOOL_DIR UV_TOOL_BIN_DIR \
        EVERMATTER_MANAGED_INSTALL_MANIFEST EVERMATTER_TRANSITION_RECEIPT_ROOT $(compgen -e | grep -E '^(EVERMATTER|EXOMEM)_UNATTENDED_' || true); do
        [[ "$name" != EVERMATTER_UNATTENDED_BACKUP_CWD && "$name" != EXOMEM_UNATTENDED_BACKUP_CWD \
            && "$name" != EVERMATTER_UNATTENDED_INDEX_FILE && -n "${!name+x}" ]] && setenv+=(--setenv="$name=${!name}")
    done
    setenv+=(--setenv="EVERMATTER_UNATTENDED_BACKUP_CWD=$caller_directory")
    # An index URL can carry a mirror's credentials, and --setenv shows it in the process list and the unit's
    # properties. The run reads these from a private file instead, and deletes it.
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 && -d "$RUNTIME_DIR/$UNATT_RESERVE_NAME" ]]; then
        # Forwarded settings can need space on the runtime volume before the transient unit starts.
        local UNATT_OPERATOR_FD=""
        unattended_lock_operator && unattended_release_reserve || die "could not release the reserved recovery space"
        unattended_unlock_operator
    fi
    index_file="$(unattended_write_index_settings)" || die "could not write the package index settings for the run"
    [[ -z "$index_file" ]] || setenv+=(--setenv="EVERMATTER_UNATTENDED_INDEX_FILE=$index_file")
    # The run takes the unit-name lock itself, so a closed terminal cannot free it mid-run; this caller only waits.
    if [[ -n "$MANAGED_UNIT_LOCK_FD" ]]; then
        exec {MANAGED_UNIT_LOCK_FD}>&-
        MANAGED_UNIT_LOCK_FD=""
    fi
    # A deferral is not a failure, so `systemctl --user --failed` must not list it.
    systemd-run --user --quiet --unit="$unit" --service-type=exec \
        --property=SuccessExitStatus="$UNATTENDED_DEFER_STATUS" \
        --description="Unattended Evermatter upgrade of $SERVICE_ID" \
        --working-directory="$REPO_ROOT" "${setenv[@]}" \
        -- bash "$SCRIPT_DIR/upgrade.sh" "$@" \
        || { [[ -z "$index_file" ]] || rm -f -- "$index_file"; die "could not start the transient unit $unit"; }
    echo "Unattended install running as $unit; follow it with: journalctl --user -u $unit -f"
    while :; do
        state="$(systemctl --user show "$unit" --property ActiveState --value 2>/dev/null || true)"
        case "$state" in
            inactive|failed) break ;;
            "") empty=$((empty + 1)); (( empty < 10 )) || die "lost the transient unit $unit; read its journal: journalctl --user -u $unit" ;;
            *) empty=0 ;;
        esac
        sleep "$UNATTENDED_POLL"
    done
    # The run deletes the file when it reads it. A run that never got that far leaves it.
    [[ -z "$index_file" ]] || rm -f -- "$index_file"
    evermatter_print_unattended_report "$UNATT_HELPER" "$RUNTIME_DIR" || true
    outcome="$(json_get "$(cat "$RUNTIME_DIR/$EXOMEM_UNATTENDED_REPORT_NAME" 2>/dev/null || echo '{}')" 'print(s.get("outcome", ""))' 2>/dev/null || true)"
    [[ "$state" != "failed" && "$outcome" == "completed" ]] && exit 0
    if [[ "$outcome" == "deferred" ]]; then
        echo "upgrade: the unattended install waited for the busy service and changed nothing; run it again later." >&2
        exit "$UNATTENDED_DEFER_STATUS"
    fi
    echo "upgrade: the unattended install did not complete; the transient unit $unit stays failed until the next run." >&2
    exit 1
}

# The next step after a refresh that left the unit stopped: the resume, never a new run.
unattended_resume_next() {
    printf 'correct the cause and finish the refresh with: %s. The unit stays stopped: do not start it by hand, and do not run --unattended again, which refuses until the resume succeeds' "$(unattended_resume_command)"
    [[ "$UNATTENDED" == 0 || -n "$PACKAGE_VERSION" ]] \
        || printf '. The resume stages no release; the next unattended install does'
}

# Write the report for the run as it stands. $1 is the outcome.
unattended_report() {
    local outcome="$1" next="$UNATT_NEXT" finished="" detail="$UNATT_DETAIL"
    [[ "$outcome" == "running" ]] || finished="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    [[ -z "$UNATT_COPY_NOTE" ]] || detail="${detail:+$detail; }$UNATT_COPY_NOTE"
    if [[ "$outcome" == "running" && -z "$next" && "$UNATT_UNIT_STATE" == "stopped" ]]; then
        next="$(unattended_resume_next)"
    elif [[ "$outcome" == "running" && -z "$next" && "$UNATT_RECEIPT_OPEN" == 1 ]]; then
        next="finish the refresh with: $(unattended_resume_command)"
    fi
    if [[ "$outcome" == "failed" && -z "$next" ]]; then
        next="read the journal with: journalctl --user -u $(unattended_unit_name) -u $SERVICE_ID; then "
        if [[ "$UNATT_UNIT_STATE" == "stopped" ]]; then
            next+="$(unattended_resume_next)"
        elif [[ "$RESUME_STOPPED_TRANSITION" == 1 && "$UNATT_UNIT_STATE" == unknown ]]; then
            next+="retry the interrupted refresh with: $(unattended_resume_command)"
        else
            next+="run bash scripts/upgrade.sh --unattended again"
        fi
    fi
    evermatter_write_unattended_report "$UNATT_HELPER" "$RUNTIME_DIR" \
        "outcome=$outcome" "step=$UNATT_STEP" "detail=$detail" "unit_state=$UNATT_UNIT_STATE" \
        "journal_unit=$SERVICE_ID" "run_unit=$(unattended_unit_name)" "next_step=$next" \
        "refreshed=$([[ "$UNATT_REFRESHED" == 1 ]] && echo true || echo false)" "triggers=$UNATT_TRIGGERS" \
        "rollback_version=$UNATT_ROLLBACK_VERSION" "restored_version=$UNATT_RESTORED_VERSION" \
        "vault_store=$UNATT_STORE" "warm_state=$UNATT_WARM" "started_at=$UNATT_STARTED" "finished_at=$finished" \
        "deferred_since=$([[ "$outcome" != deferred ]] || echo "$UNATT_DEFERRED_SINCE")"
}

# When the previous run's deferral chain began, or nothing when the previous run did not defer.
unattended_previous_deferral() {
    "$UNATT_HELPER" -I - "$RUNTIME_DIR/$EXOMEM_UNATTENDED_REPORT_NAME" <<'PY' 2>/dev/null || true
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        report = json.load(handle)
except (OSError, ValueError):
    raise SystemExit(0)
if isinstance(report, dict) and report.get("outcome") == "deferred":
    since = report.get("deferred_since") or report.get("started_at")
    if isinstance(since, str):
        print(since)
PY
}

# The run's one exit path keeps recovery authority and reports the state it can prove.
unattended_exit() {
    local status=$?
    trap - EXIT
    # A second signal must not end the stop or the report half-way.
    trap '' TERM INT
    # A full volume can prevent even the failed receipt and report from replacing their predecessors.
    if [[ "$UNATT_OWNS_RESERVE" == 1 && -n "$UNATT_OPERATOR_FD" ]]; then
        unattended_release_reserve || echo "upgrade: could not release recovery space" >&2
    fi
    if [[ "$status" != 0 && -n "$UNATT_STOP_ATTEMPT" && -n "$UNATT_STOP_FD" ]]; then
        local protection phase
        protection="$(unattended_stop_tool status "$RUNTIME_DIR" 2>/dev/null || true)"
        phase="$(json_get "$protection" 'print((s or {}).get("phase", "unknown"))' 2>/dev/null || true)"
        if [[ "$phase" == prepared ]] && unattended_withdraw_unit_stop; then
            UNATT_UNIT_STATE="unchanged"
        else
            [[ "$UNATT_UNIT_STATE" != unchanged ]] || UNATT_UNIT_STATE="unknown"
            [[ -n "$UNATT_NEXT" ]] || UNATT_NEXT="finish the recorded stop with: $(unattended_resume_command)"
        fi
    elif [[ "$status" != 0 && "$UNATT_RECEIPT_OPEN" == 1 ]]; then
        unattended_cleanup_failed_refresh || true
        if [[ "$UNATT_UNIT_STATE" != stopped || -n "$UNATT_NEXT" ]]; then
            UNATT_NEXT="${UNATT_NEXT:+$UNATT_NEXT; }correct the cause and finish the refresh with: $(unattended_resume_command)"
        fi
    fi
    unattended_unlock_stop
    [[ -z "$UNATT_SCRATCH" ]] || rm -rf -- "$UNATT_SCRATCH" \
        || echo "upgrade: could not remove the run's scratch directory $UNATT_SCRATCH" >&2
    unattended_unlock_operator
    if [[ "$status" == "$UNATTENDED_DEFER_STATUS" && "$UNATT_DEFERRED" == 1 ]]; then
        unattended_report deferred || echo "upgrade: the unattended report could not be written to $RUNTIME_DIR" >&2
    elif [[ "$status" != 0 ]]; then
        [[ -n "$UNATT_DETAIL" ]] || UNATT_DETAIL="the script ended with status $status"
        unattended_report failed || echo "upgrade: the unattended report could not be written to $RUNTIME_DIR" >&2
    fi
    [[ -z "$UNATT_BACKUP_SCRATCH" ]] || rm -rf -- "$UNATT_BACKUP_SCRATCH" \
        || echo "upgrade: could not remove the backup's scratch directory $UNATT_BACKUP_SCRATCH" >&2
    exit "$status"
}

# A signal ends the run as a failure. Without this, the exit path would read the status of the command that
# was in flight, and a command that exits 0 would hide the death. $1 is the signal, $2 the exit status.
unattended_signalled() {
    trap '' TERM INT
    UNATT_DETAIL="the run was ended by SIG$1 at step $UNATT_STEP"
    echo "upgrade: $UNATT_DETAIL" >&2
    exit "$2"
}

# End a run that changed nothing because the service stayed busy for the whole wait. It reports `deferred`,
# not `failed`, and exits with UNATTENDED_DEFER_STATUS, so a scheduled caller retries on its next run.
# $1 is the reason, $2 the unit's state (default unchanged).
unattended_defer() {
    UNATT_DEFERRED=1
    UNATT_DEFERRED_SINCE="${UNATT_DEFERRED_SINCE:-$UNATT_STARTED}"
    UNATT_UNIT_STATE="${2:-unchanged}"
    UNATT_NEXT="nothing to do: the next unattended install retries; to retry now, run bash scripts/upgrade.sh --unattended"
    unattended_detail "$1"
    echo "upgrade: deferred: $1; the service still serves and the next run retries" >&2
    exit "$UNATTENDED_DEFER_STATUS"
}

# Stop and report. $1 is the unit's state, $2 the next step for the operator, the rest the message.
unattended_die() {
    UNATT_UNIT_STATE="$1"
    UNATT_NEXT="$2"
    # An interrupted start can leave a replacement serving even when we cannot read the active record.
    if [[ "$1" == "unchanged" && "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        UNATT_UNIT_STATE="unknown"
        [[ -z "$UNATT_NEXT" ]] || UNATT_NEXT+="; then run: $(unattended_resume_command)"
    fi
    shift 2
    die "$*"
}

unattended_readiness() {
    curl -sS --max-time 10 "http://127.0.0.1:$PORT/health/ready" 2>/dev/null
}

unattended_mcp_status() {
    curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:$PORT/mcp" 2>/dev/null
}

# The seconds a cold worker may warm: the window the supervisor itself gives a cold start, from its own rule
# and the unit's own setting. A shorter wait here would stop a unit that the supervisor would still let warm.
unattended_cold_start_window() {
    local configured
    configured="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_COLD_START_SECONDS "$UNATT_HELPER")" || return 1
    (
        # An unset value keeps the supervisor's own default, which cold_start_window() applies.
        if [[ -n "$configured" ]]; then evermatter_export_setting EVERMATTER_COLD_START_SECONDS "$configured"; else unset EVERMATTER_COLD_START_SECONDS; fi
        "$1" -c 'from exomem.service_manager import cold_start_window; print(int(cold_start_window()))'
    )
}

# D2: which trigger, read from its own source, makes a refresh due. Sets UNATT_TRIGGERS.
unattended_triggers() {
    local blocker serving_python serving_version launcher_version launcher_digest serving_digest
    local body reason="" newer=0 triggers=()
    if [[ "$REFRESH_LAUNCHER" == 1 ]]; then
        UNATT_TRIGGERS="requested"
        return 0
    fi
    blocker="$(json_get "$STATUS" 'print(s.get("upgrade_blocker") or "")')" \
        || unattended_die unchanged "" "the supervisor's status could not be read for its upgrade blocker"
    [[ -z "$blocker" ]] || triggers+=(upgrade_blocker)
    serving_python="$(json_get "$STATUS" 'print((s.get("active") or {}).get("python") or "")')" || serving_python=""
    serving_version="$(json_get "$STATUS" 'print((s.get("active") or {}).get("version") or "")')" || serving_version=""
    if [[ -n "$serving_python" && "$serving_python" != "$VENV_PYTHON" ]]; then
        launcher_version="$(evermatter_installed_version "$VENV_PYTHON" -I || true)"
        launcher_digest="$(evermatter_supervisor_revision "$VENV_PYTHON" || true)"
        serving_digest="$(evermatter_supervisor_revision "$serving_python" || true)"
        if [[ -z "$launcher_version" || -z "$launcher_digest" || -z "$serving_digest" ]]; then
            echo "Supervisor revision: unreadable (launcher '${launcher_version:-?}', serving '${serving_version:-?}'); that trigger is not evaluated." >&2
        elif [[ "$launcher_digest" != "$serving_digest" ]]; then
            evermatter_release_is_newer "$VENV_PYTHON" "$serving_version" "$launcher_version" || newer=$?
            case "$newer" in
                0) triggers+=(supervisor_revision) ;;
                1) echo "Supervisor revision: differs, but serving $serving_version is not newer than launcher $launcher_version; no refresh." ;;
                *) echo "Supervisor revision: versions unreadable ('$serving_version', '$launcher_version'); that trigger is not evaluated." >&2 ;;
            esac
        fi
    fi
    if body="$(unattended_readiness)" && [[ -n "$body" ]]; then
        reason="$(json_get "$body" 'print((s.get("original_storage") or {}).get("reason") or "")' 2>/dev/null || true)"
        [[ "$reason" != "launcher_support_unproven" ]] || triggers+=(launcher_support_unproven)
    else
        echo "Readiness: /health/ready was unreadable; the original-storage trigger is not evaluated." >&2
    fi
    local IFS=,
    UNATT_TRIGGERS="${triggers[*]:-}"
}

unattended_backup_command() (
    local config="$1" directory="$2"
    shift 2
    cd -- "$directory" || return
    evermatter_export_setting EVERMATTER_VAULT_PATH "$VAULT"
    evermatter_export_setting EVERMATTER_STATE_ROOT "$MANAGED_STATE_ROOT"
    evermatter_export_setting EVERMATTER_VAULT_BACKUP_CONFIG "$config"
    # The caller directory is for backup data paths. Import the worker's installed package.
    "$ACTIVE_PYTHON" -I -m exomem backup "$@" --json
)

# D4: use the active worker's interpreter and the unit's vault and state settings.
unattended_backup() {
    local config directory="$PWD" checked started result
    unattended_step precondition:backup
    config="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_VAULT_BACKUP_CONFIG "$VENV_PYTHON")" || config=""
    if [[ -z "$config" ]]; then
        config="$(evermatter_process_setting EVERMATTER_VAULT_BACKUP_CONFIG)"
        directory="${EVERMATTER_UNATTENDED_BACKUP_CWD:-${EXOMEM_UNATTENDED_BACKUP_CWD:-$PWD}}"
    fi
    [[ -n "$config" ]] || unattended_die unchanged \
        "provide EVERMATTER_VAULT_BACKUP_CONFIG in the service or invoking environment, then run bash scripts/upgrade.sh --unattended again" \
        "the vault backup is not configured: EVERMATTER_VAULT_BACKUP_CONFIG is empty in both environments"
    # The service root may sit in the vault. Keep backup credentials in private external scratch.
    UNATT_BACKUP_SCRATCH="$(mktemp -d /tmp/evermatter-checked-backup.XXXXXXXX)" \
        || unattended_die unchanged "check that /tmp can hold private backup settings" "could not stage the backup settings"
    checked="$UNATT_BACKUP_SCRATCH/backup-config.json"
    (cd -- "$directory" && "$VENV_PYTHON" -I "$REPO_ROOT/src/evermatter/backup_repository.py" "$config" "$VAULT" "$checked") \
        || unattended_die unchanged "check the vault's backup configuration and place a local repository outside the vault" \
            "the backup configuration did not verify an external repository"
    started="$(date +%s)"
    unattended_backup_command "$checked" "$directory" run >/dev/null \
        || unattended_die unchanged "run $ACTIVE_PYTHON -I -m exomem backup status, fix what it names, then run again" \
            "the backup run under the active worker's interpreter failed"
    result="$(unattended_backup_command "$checked" "$directory" status)" \
        || unattended_die unchanged "run $ACTIVE_PYTHON -I -m exomem backup status and fix what it names" \
            "the backup status could not be read under the active worker's interpreter"
    json_get "$result" '
import datetime
last = s.get("last_backup") or {}
ok = s.get("state") == "configured" and last.get("state") == "complete" and s.get("findings") == []
if ok:
    done = datetime.datetime.fromisoformat(str(last.get("last_success")).replace("Z", "+00:00")).timestamp()
    ok = done >= float(sys.argv[1]) - 2
sys.exit(0 if ok else 1)' "$started" 2>/dev/null \
        || unattended_die unchanged "run $ACTIVE_PYTHON -I -m exomem backup status and fix what it names" \
            "the backup is stale or has findings: no complete backup at or after this run's start, or the status lists findings"
}

# D3 item 10: consecutive status reads over a bounded window show no active and no queued request.
unattended_quiet() {
    local reads quiet=0 reading="no reading"
    unattended_step precondition:quiet_ingress
    # The window is a count of reads, not a clock: a second-resolution deadline can end the window between
    # two reads that were both quiet.
    reads="$(awk -v window="$UNATTENDED_QUIET_WINDOW" -v interval="$UNATTENDED_QUIET_INTERVAL" \
        'BEGIN { n = int(window / interval); print (n < 1 ? 1 : n) }')"
    while (( reads > 0 )); do
        reading="$(json_get "$(managed_status 2>/dev/null || true)" 'ing=s.get("ingress") or {}; print("active=%s queued=%s" % (ing.get("active"), ing.get("queued")))' 2>/dev/null || echo "no reading")"
        if [[ "$reading" == "active=0 queued=0" ]]; then quiet=$((quiet + 1)); else quiet=0; fi
        (( quiet < UNATTENDED_QUIET_READS )) || return 0
        reads=$((reads - 1))
        sleep "$UNATTENDED_QUIET_INTERVAL"
    done
    unattended_die unchanged "run bash scripts/upgrade.sh --unattended again when requests are not in flight" \
        "ingress stayed busy for ${UNATTENDED_QUIET_WINDOW}s (last read: $reading); nothing was stopped"
}

# D13: a serving worker from before stop reservation keeps serving. An unattended run stages through the
# ordinary handoff, and the worker it starts records the proof that a later refresh needs. Sets
# UNATT_REFRESH_DEFERRED, or ends the run when the ordinary handoff cannot replace the launcher's role.
unattended_defer_legacy_refresh() {
    local blocker cause="the serving worker predates stop reservation, so it cannot prove its vault and state root before a stop"
    blocker="$(json_get "$STATUS" 'print(s.get("upgrade_blocker") or "")')" \
        || unattended_die unchanged "" "the supervisor's status could not be read for its upgrade blocker"
    if [[ -n "$blocker" ]]; then
        unattended_die unchanged \
            "upgrade the launcher venv offline, as \"A supervisor older than the vault's state\" in docs/managed-service-upgrades.md describes" \
            "$cause, and the supervisor's upgrade blocker refuses the ordinary handoff"
    fi
    if [[ "$REFRESH_LAUNCHER" == 1 ]]; then
        unattended_die unchanged "stage this release with bash scripts/upgrade.sh --unattended, then refresh the launcher" "$cause"
    fi
    UNATT_REFRESH_DEFERRED=1
    UNATT_DETAIL="the launcher refresh waits for a later run: $cause; the release was staged through the ordinary handoff"
    echo "Launcher refresh deferred: $cause. Staging through the ordinary handoff instead."
}

# Install the launcher from the serving version's artifact, with the lock that artifact carries. The serving
# worker's own lock can differ: it may come from a locally staged wheel with the same version.
# `--dry-run` changes nothing in the launcher: it reads the lock from the artifact in a scratch venv.
unattended_install_launcher() {
    local status
    if [[ "${1:-}" != --dry-run ]]; then
        # The preflight already read this artifact's lock; the stopped unit does not wait for a second probe.
        if [[ "${UNATT_LAUNCHER_LOCK_READ:-0}" == 1 ]]; then
            evermatter_install_release "$VENV_PYTHON" "$LAUNCHER_REQUIREMENT" "$UNATT_LAUNCHER_LOCK" "$@"
        else
            evermatter_install_managed "$VENV_PYTHON" "$PROFILE" "$LAUNCHER_REQUIREMENT" "$@"
        fi
        return
    fi
    # The probe stays in the run's scratch, which the run removes, so the install can use its lock.
    mkdir -p -- "$UNATT_SCRATCH/probe" || return 1
    UNATT_LAUNCHER_LOCK="$(evermatter_release_lock_probe "$VENV_PYTHON" "$PROFILE" "$LAUNCHER_REQUIREMENT" "$UNATT_SCRATCH/probe")" \
        && if [[ -n "$UNATT_LAUNCHER_LOCK" ]]; then
            evermatter_install_lock "$VENV_PYTHON" "$UNATT_LAUNCHER_LOCK" --dry-run
        else
            uv pip install --dry-run --python "$VENV_PYTHON" "$LAUNCHER_REQUIREMENT"
        fi
    status=$?
    [[ "$status" != 0 ]] || UNATT_LAUNCHER_LOCK_READ=1
    return "$status"
}

# D3: every precondition of the stop. A failed one stops nothing.
unattended_preconditions() {
    local main_pid listeners repair body
    local protocol
    unattended_step precondition:supervisor_ready
    [[ "$(json_get "$STATUS" 't = s.get("transition"); print("ready" if s.get("phase") == "ready" and s.get("pending") is None and (t is None or (s.get("last_transition") or {}).get("transition") == t) else "not ready")')" == "ready" ]] \
        || unattended_die unchanged "read the transition with: $VENV_PYTHON -m exomem.service_upgrade --runtime-dir $RUNTIME_DIR --status" \
            "the supervisor is not ready, or a transition is pending"
    if [[ -e "$LEGACY_TRANSITION_RECEIPT" || -L "$LEGACY_TRANSITION_RECEIPT" ]]; then
        unattended_die unchanged "finish it with bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition, or remove the receipt after reading it" \
            "a transition receipt already exists at $LEGACY_TRANSITION_RECEIPT; an earlier refresh did not finish"
    fi

    unattended_step precondition:active_interpreter
    ACTIVE_PYTHON="$(json_get "$STATUS" 'print((s.get("active") or {}).get("python") or "")')" || ACTIVE_PYTHON=""
    SERVING_VERSION="$(json_get "$STATUS" 'print((s.get("active") or {}).get("version") or "")')" || SERVING_VERSION=""
    [[ -n "$ACTIVE_PYTHON" && -n "$SERVING_VERSION" && "$ACTIVE_PYTHON" != "$VENV_PYTHON" ]] \
        || unattended_die unchanged "stage the serving release once with bash scripts/upgrade.sh, then refresh the launcher" \
            "the launcher still owns the active worker, so no other interpreter can read the vault's state"
    [[ -x "$ACTIVE_PYTHON" && -f "$(dirname "$(dirname "$ACTIVE_PYTHON")")/pyvenv.cfg" ]] \
        || unattended_die unchanged "run bash scripts/upgrade.sh to stage the release again" \
            "the active worker's release directory is not intact: $ACTIVE_PYTHON"

    # D13: only a worker with stop reservation records the placement that the stop needs as proof.
    unattended_step precondition:stop_reservation_support
    protocol="$("$ACTIVE_PYTHON" -I "$EXOMEM_MANAGED_STOP_TOOL" capability)" \
        || unattended_die unchanged "run bash scripts/upgrade.sh to stage the release again" \
            "the active worker's stop reservation support could not be read"
    case "$protocol" in
        supported) ;;
        legacy)
            unattended_defer_legacy_refresh
            return 0
            ;;
        *) unattended_die unchanged "run the upgrade from a checkout of the serving release or newer" \
            "the active worker uses a stop reservation protocol that this checkout does not know" ;;
    esac

    unattended_step precondition:sole_listener
    main_pid="$(evermatter_service_worker_pid "$SERVICE_ID")"
    listeners="$(evermatter_listener_pids "$PORT")" \
        || unattended_die unchanged "check the listeners on port $PORT by hand" "the listeners on port $PORT could not be read"
    [[ "$main_pid" =~ ^[1-9][0-9]*$ && "$listeners" == "$main_pid" ]] \
        || unattended_die unchanged "find what else listens on port $PORT" \
            "the unit's main process $main_pid is not the only listener on port $PORT (found: $(printf '%s' "$listeners" | tr '\n' ' '))"
    UNATT_MAIN_PID="$main_pid"
    LISTENER_PIDS_BEFORE="$listeners"

    unattended_verify_unit_binding "$main_pid" "$STATUS" \
        || unattended_die unchanged "check the loaded unit and the running worker's vault and state root" \
            "the backup could not be bound to the running service"
    unattended_step precondition:no_full_repair
    body="$(unattended_readiness || true)"
    repair="$(json_get "${body:-null}" 'print(((s.get("retrieval") or {}).get("repair") or {}).get("phase") or "idle")' 2>/dev/null)" \
        || unattended_die unchanged "check /health/ready on port $PORT" "readiness could not be read to prove that no full lexical repair is running"
    if unattended_full_repair "$repair"; then
        unattended_die unchanged "run bash scripts/upgrade.sh --unattended again after the repair finishes" \
            "a full lexical repair is running (phase $repair)"
    fi

    unattended_step precondition:launcher_install_resolves
    command -v uv >/dev/null 2>&1 || unattended_die unchanged "install uv or put it on PATH" "uv was not found on PATH"
    # uv's own reason goes to the journal; the report keeps no index URL.
    unattended_install_launcher --dry-run >/dev/null \
        || unattended_die unchanged "check that $LAUNCHER_REQUIREMENT and its dependency lock resolve from the package index: rerun the probe with uv pip install --dry-run" \
            "the serving release, or the dependency lock its artifact carries, does not resolve as a launcher install: $LAUNCHER_REQUIREMENT"

    unattended_step precondition:offline_rollback_install
    unattended_lock_operator || unattended_die unchanged "retry after the other managed operation finishes" \
        "another managed operator holds the unit binding"
    unattended_read_unit_stop || unattended_die unknown "inspect the recorded managed operation" "could not read the stop reservation"
    unattended_require_fresh_stop
    unattended_retire_copy "" note || unattended_die unchanged "" "could not retire the previous rollback set"
    UNATT_ROLLBACK_VERSION="$(evermatter_installed_version "$VENV_PYTHON" -I || true)"
    unattended_prepare_rollback || unattended_die unchanged \
        "check free space and the launcher directory in the journal, then retry the upgrade" \
        "the launcher could not be copied and verified offline"
    unattended_backup
    unattended_quiet
}

unattended_image() {
    local action="$1" directory="$2"
    shift 2
    if [[ "$action" == clear || "$action" == publish || "$action" == match ]]; then
        local proof
        proof="$(unattended_image_proof "$directory/$UNATT_RECORD_NAME")" && [[ -n "$proof" ]] || return 1
        set -- "$@" "$proof"
        [[ "$action" != match ]] \
            || set -- "$@" "$(sed -n "s/^$UNATT_DIGEST_HEADER//p" "$directory/$UNATT_RECORD_NAME" | tr '\n' ' ')"
    fi
    local worker=()
    # A fresh run that withdraws before reading the active worker runs this with the launcher's own interpreter.
    # Its root is the launcher itself, so protecting it would refuse every layout check.
    [[ "$ACTIVE_PYTHON" == "$VENV_PYTHON" ]] || worker=("${ACTIVE_PYTHON%/bin/*}")
    "$ACTIVE_PYTHON" -I -S "$SCRIPT_DIR/launcher_rollback.py" "$action" "$VENV_PYTHON" \
        "$directory/$UNATT_IMAGE_NAME" "$UNATT_RECORD_NAME" "$UNATT_RESERVE_NAME" "$@" "$VAULT" "$MANAGED_STATE_ROOT" "$UNIT_FILE" "$BINDING_PATH" "${worker[@]}"
}

unattended_image_proof() {
    sed -n "2s/^$UNATT_IMAGE_HEADER//p" "$1"
}

unattended_read_rollback() {
    [[ -s "$ROLLBACK_SET" ]] || return 1
    UNATT_ROLLBACK_VERSION="$(sed -n "1s/^$UNATT_VERSION_HEADER//p" "$ROLLBACK_SET")" || return 1
    UNATT_IMAGE="$(unattended_image_proof "$ROLLBACK_SET")" || return 1
    if [[ -z "$UNATT_IMAGE" && ( -e "$RUNTIME_DIR/$UNATT_IMAGE_NAME" || -L "$RUNTIME_DIR/$UNATT_IMAGE_NAME" ) ]]; then
        return 1
    fi
    UNATT_ROLLBACK_CACHE="$(sed -n '2s/^# uv-cache-dir: //p' "$ROLLBACK_SET")" || return 1
    [[ -z "$UNATT_ROLLBACK_CACHE" || "$UNATT_ROLLBACK_CACHE" == /* ]]
}

unattended_freeze() (
    # Inventory must survive the loss of the mirror settings and the shared cache.
    local key
    for key in "${!UV_@}"; do unset "$key"; done
    TMPDIR="$UNATT_SCRATCH" uv pip freeze --no-config --no-cache --offline --python "$1" | LC_ALL=C sort
)

unattended_check_packages() {
    local python="$1" freeze="$2"
    [[ "$(evermatter_installed_version "$python" -I -B)" == "$UNATT_ROLLBACK_VERSION" ]] &&
        unattended_freeze "$python" >"$UNATT_SCRATCH/rebuilt.txt" &&
        sed '/^#/d' "$freeze" | cmp -s - "$UNATT_SCRATCH/rebuilt.txt"
}

unattended_prepare_rollback() {
    local freeze="$UNATT_SCRATCH/$UNATT_RECORD_NAME"
    [[ -n "$UNATT_ROLLBACK_VERSION" ]] || return 1
    UNATT_IMAGE="$(unattended_image prepare "$UNATT_SCRATCH" "$UNATT_SCRATCH_TEMPLATE")" || return 1
    (
        umask 077
        exec >"$freeze" || exit 1
        printf '%s%s\n%s%s\n' "$UNATT_VERSION_HEADER" "$UNATT_ROLLBACK_VERSION" "$UNATT_IMAGE_HEADER" "$UNATT_IMAGE" || exit 1
        unattended_freeze "$VENV_PYTHON"
    ) && grep -q '^[^#]' "$freeze" &&
        unattended_check_packages "$UNATT_SCRATCH/$UNATT_IMAGE_NAME/bin/python" "$freeze"
}

# Reserve blocks and inodes for the small receipt and report replacements even if uv fills the volume.
unattended_reserve_identity() {
    local reserve="$1" ids proof
    [[ -d "$reserve" && ! -L "$reserve" && -f "$reserve/blocks" && ! -L "$reserve/blocks" ]] || return 1
    ids="$(stat -c %i -- "$reserve" "$reserve/blocks")" || return 1
    proof="$(unattended_image_proof "$RUNTIME_DIR/$UNATT_RECORD_NAME")" && [[ -n "$proof" ]] || return 1
    printf '%s%s %s' "$UNATT_IMAGE_HEADER" "$proof" "${ids//$'\n'/ }"
}

unattended_reserve_recovery() {
    local staged="$UNATT_SCRATCH/$UNATT_RESERVE_NAME" reserve="$RUNTIME_DIR/$UNATT_RESERVE_NAME" identity
    # Publish both inodes with their identity. A resume must never find a half-written allocation.
    mkdir -m 700 -- "$staged" && : >"$staged/blocks" || return 1
    identity="$(unattended_reserve_identity "$staged")" && printf '%s\n' "$identity" >"$staged/blocks" &&
        sync "$staged/blocks" "$staged" && mv -Tn -- "$staged" "$reserve" && [[ ! -e "$staged" ]] || return 1
    UNATT_OWNS_RESERVE=1
    fallocate -l 1M "$reserve/blocks" && sync "$reserve/blocks" "$reserve" "$RUNTIME_DIR"
}

unattended_release_reserve() {
    local reserve="$RUNTIME_DIR/$UNATT_RESERVE_NAME" identity recorded
    [[ ! -L "$reserve" ]] || return 1
    if [[ -e "$reserve" ]]; then
        if [[ -e "$reserve/blocks" || -L "$reserve/blocks" ]]; then
            identity="$(unattended_reserve_identity "$reserve")" && IFS= read -r -n 512 recorded <"$reserve/blocks" &&
                [[ "$recorded" == "$identity" ]] || return 1
            rm -f -- "$reserve/blocks" || return 1
        fi
        # A previous attempt can die between unlink and rmdir. Never remove other directory contents.
        rmdir -- "$reserve" || return 1
    fi
    UNATT_OWNS_RESERVE=0
}

unattended_install_rollback() {
    if [[ -n "$UNATT_IMAGE" ]]; then
        unattended_image restore "$RUNTIME_DIR" "$UNATT_IMAGE" &&
            unattended_check_packages "$VENV_PYTHON" "$ROLLBACK_SET"
    else
        # Older transitions recorded only a freeze and, optionally, the original cache location.
        ( [[ -z "$UNATT_ROLLBACK_CACHE" ]] || export UV_CACHE_DIR="$UNATT_ROLLBACK_CACHE"
          uv pip install --offline --python "$VENV_PYTHON" --compile-bytecode -r "$ROLLBACK_SET" )
    fi
}

# A running parser pass re-reads the stored pages while recall answers, so the run reports it and never waits for it.
unattended_report_parser_pass() {
    local body summary state pages_done pages_total
    body="$(unattended_readiness || true)"
    [[ -n "$body" ]] || return 0
    summary="$(json_get "$body" 'p=(s.get("retrieval") or {}).get("parser_pass") or {}; print(p.get("state", "unknown"), p.get("pages_done"), p.get("pages_total"))' 2>/dev/null)" || return 0
    read -r state pages_done pages_total <<<"$summary"
    [[ "$state" == running ]] || return 0
    if [[ "$pages_done" =~ ^[0-9]+$ && "$pages_total" =~ ^[0-9]+$ ]]; then
        echo "Parser pass: stored pages are being re-read ($pages_done of $pages_total)."
    else
        echo "Parser pass: stored pages are being re-read."
    fi
}

# D6: wait until the catalogue repair and the embedding matrix warm have settled.
unattended_wait_full_warm() {
    local deadline=$((SECONDS + WARM_BUDGET)) body summary retrieval repair matrix left pause
    unattended_step warm_wait
    while (( SECONDS < deadline )); do
        body="$(unattended_readiness || true)"
        if [[ -n "$body" ]] && summary="$(json_get "$body" 'r=s.get("retrieval") or {}; print(r.get("state", "none"), (r.get("repair") or {}).get("phase") or "idle", (s.get("matrix_warm") or {}).get("state", "absent"))' 2>/dev/null)"; then
            read -r retrieval repair matrix <<<"$summary"
            # Wait while retrieval is not serving or a full repair runs, as while the matrix warm runs.
            if [[ "$retrieval" != ready && "$retrieval" != lagging ]] || unattended_full_repair "$repair"; then
                matrix="running"
            fi
            case "$matrix" in
                running|deferred) ;;
                absent)
                    # The serving release predates the field: the repair is done, the matrix load unobserved.
                    left=$((deadline - SECONDS))
                    pause=$((UNATTENDED_SETTLE < left ? UNATTENDED_SETTLE : left))
                    echo "Warm: this release reports no matrix warm state; settling for ${pause}s."
                    sleep "$pause"
                    UNATT_WARM="unknown"
                    return 0 ;;
                *)
                    UNATT_WARM="$matrix"
                    return 0 ;;
            esac
        fi
        sleep "$UNATTENDED_POLL"
    done
    unattended_die serving "wait for the warm to finish (journalctl --user -u $SERVICE_ID), then run bash scripts/upgrade.sh to stage the release" \
        "the service did not finish its warm within ${WARM_BUDGET}s after the launcher refresh; nothing was staged"
}

unattended_wait_ready_status() {
    local deadline=$((SECONDS + WARM_BUDGET)) status
    while :; do
        status="$(managed_status 2>/dev/null || true)"
        if [[ -n "$status" ]] \
            && [[ "$(json_get "$status" 'print("ready" if s.get("phase") == "ready" and (s.get("active") or {}).get("python") else "waiting")' 2>/dev/null || true)" == ready ]]; then
            printf '%s\n' "$status"
            return 0
        fi
        (( SECONDS < deadline )) || return 1
        sleep "$UNATTENDED_POLL"
    done
}

# D5 steps 6 and 7: start the unit and verify what is serving.
unattended_start_and_verify() {
    local worker status_json code
    UNATT_VERIFIED_WORKER=""
    unattended_step start
    systemctl --user daemon-reload \
        || unattended_die stopped "" "the user manager could not load the installed unit"
    if ! unattended_verify_unit_binding; then
        UNATT_RECEIPT_OPEN=0
        unattended_die unknown "check the loaded unit's environment binding" \
            "the installed launcher cannot start with the recorded vault and state root"
    fi
    unattended_verify_unit_launcher \
        || unattended_die stopped "restore the loaded unit's Python import settings and resume" \
            "the loaded unit cannot prove that it will import the installed launcher"
    evermatter_update_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" starting
    UNATT_UNIT_STATE=unknown
    unattended_report running || true
    systemctl --user start "$SERVICE_ID" \
        || unattended_die stopped "" "the unit failed to start after the launcher install"
    worker="$(evermatter_wait_worker_pid 60 "$SERVICE_ID")" \
        || unattended_die stopped "" "the unit started without an observable main process"
    UNATT_STARTED_MAIN="$worker"
    evermatter_update_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" starting "$worker"
    evermatter_assert_listener_owned_by_worker "$PORT" "$worker" \
        || unattended_die stopped "" "the unit's main process $worker does not own port $PORT"
    unattended_step verify
    status_json="$(unattended_wait_ready_status)" \
        || unattended_die stopped "" "the supervisor did not report phase ready within ${WARM_BUDGET}s of the start"
    unattended_verify_unit_launcher "$worker" \
        || unattended_die unknown "check the loaded unit's Python import settings" \
            "the running supervisor does not prove that it imported the installed launcher"
    UNATT_VERIFIED_WORKER="$(unattended_verify_unit_binding "$worker" "$status_json" "" --worker-generation)" \
        || unattended_die stopped "check the loaded unit's environment binding" \
            "the started launcher and worker do not match the recorded vault and state root"
    [[ -n "$(unattended_readiness || true)" ]] \
        || unattended_die stopped "" "/health/ready on port $PORT did not answer after the start"
    code="$(unattended_mcp_status || true)"
    [[ "$code" == "401" ]] \
        || unattended_die stopped "" "unauthenticated /mcp on port $PORT answered '$code', not 401"
    [[ -n "$UNATT_VERIFIED_WORKER" && "$(unattended_observe_worker_generation "$worker")" == "$UNATT_VERIFIED_WORKER" ]] \
        || unattended_die unknown "" "the worker changed during startup verification"
    unattended_verify_unit_launcher "$worker" \
        || unattended_die unknown "check the loaded unit's Python import settings" \
            "the supervisor's Python launch changed during startup verification"
    evermatter_update_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" started
    UNATT_UNIT_STATE="serving"
}

unattended_stop_tool() {
    "$UNATT_HELPER" -I "$EXOMEM_MANAGED_STOP_TOOL" "$@"
}

unattended_verify_unit_launcher() {
    unattended_stop_tool verify-unit-launcher "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" \
        --main-pid "${1:-0}"
}

unattended_verify_unit_binding() {
    local main_pid="${1:-0}" status="${2:-}" held_cleanup="${3:-}" worker_pid="" extra=("${@:4}")
    if [[ -n "$status" ]]; then
        worker_pid="$(json_get "$status" 'print(s.get("worker_pid") or "")')" || return 1
    fi
    [[ -z "$held_cleanup" ]] || extra+=(--held-cleanup "$held_cleanup")
    # The proof imports the placement rules of a release with stop reservation. The active worker's
    # interpreter has them; a launcher awaiting its refresh may predate them.
    [[ -n "$ACTIVE_PYTHON" ]] || return 1
    "$ACTIVE_PYTHON" -I "$EXOMEM_MANAGED_STOP_TOOL" verify-unit-binding "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" \
        "$BINDING_PATH" "$VAULT" "$MANAGED_STATE_ROOT" --main-pid "$main_pid" --worker-pid "${worker_pid:-0}" --port "$PORT" "${extra[@]}"
}

unattended_observe_worker_generation() {
    local supervisor="$1" current
    current="$(managed_status 2>/dev/null)" || return 1
    unattended_verify_unit_binding "$supervisor" "$current" "" --worker-generation
}

unattended_require_fresh_stop() {
    [[ ! -e "$TRANSITION_RECEIPT" && ! -L "$TRANSITION_RECEIPT" && \
        ! -e "$LEGACY_TRANSITION_RECEIPT" && ! -L "$LEGACY_TRANSITION_RECEIPT" ]] \
        || unattended_die unchanged "finish the recorded refresh with: $(unattended_resume_command)" \
            "an earlier launcher refresh needs recovery"
    [[ -z "$UNATT_STOP_ATTEMPT" ]] || unattended_die unknown "finish the recorded stop with: $(unattended_resume_command)" \
        "a protected stop is already recorded"
}

unattended_lock_operator() {
    [[ -n "$UNATT_OPERATOR_FD" ]] || evermatter_lock_managed_operator "$RUNTIME_DIR" UNATT_OPERATOR_FD
}

unattended_unlock_stop() {
    if [[ -n "$UNATT_STOP_FD" ]]; then
        exec {UNATT_STOP_FD}>&-
        UNATT_STOP_FD=""
    fi
}

unattended_unlock_operator() {
    if [[ -n "$UNATT_OPERATOR_FD" ]]; then
        exec {UNATT_OPERATOR_FD}>&-
        UNATT_OPERATOR_FD=""
    fi
}

unattended_open_stop_lock() {
    [[ -f "$RUNTIME_DIR/stop-reservation.lock" && ! -L "$RUNTIME_DIR/stop-reservation.lock" ]] || return 1
    exec {UNATT_STOP_FD}<>"$RUNTIME_DIR/stop-reservation.lock"
}

unattended_lock_stop() {
    unattended_open_stop_lock || return 1
    flock -xn "$UNATT_STOP_FD"
}

# Take the stop lock for a serving worker. A plain flock never wins while background work keeps taking new
# shared claims, so the tool holds new work back and waits, within its bound, for the running units to end.
# Returns 2 when the bound passed with work still running, 1 on any other failure. $1 is the worker PID.
# UNATT_STOP_HOLD then holds what the tool said about that work, which names it where the worker could.
unattended_drain_stop() {
    local status=0
    UNATT_STOP_HOLD=""
    unattended_open_stop_lock || return 1
    UNATT_STOP_HOLD="$(unattended_stop_tool drain-unit "$RUNTIME_DIR" "$UNATT_STOP_FD" "$1" 2>&1)" || status=$?
    [[ -z "$UNATT_STOP_HOLD" ]] || printf '%s\n' "$UNATT_STOP_HOLD" >&2
    UNATT_STOP_HOLD="${UNATT_STOP_HOLD##*managed stop: }"
    case "$status" in
        0) return 0 ;;
        3) return 2 ;;
        *) return 1 ;;
    esac
}

unattended_unit_binding() {
    unattended_stop_tool binding-digest "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT"
}

unattended_prepare_protected_stop() {
    local group="$1" supervisor="$2" status="$3" worker_pid attempt
    shift 3
    unattended_stop_tool install-helper "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" \
        --grace "$UNATTENDED_TERM_WAIT" || return 1
    unattended_verify_unit_binding "$supervisor" "$status" || return 1
    worker_pid="$(json_get "$status" 'print(s.get("worker_pid") or "")')" || return 1
    UNATT_STOP_BINDING="$(unattended_unit_binding)" || return 1
    unattended_drain_stop "$worker_pid" || return
    attempt="$(unattended_stop_tool prepare-unit "$RUNTIME_DIR" "$SERVICE_ID" "$UNATT_STOP_BINDING" \
        "$UNATT_STOP_FD" "$worker_pid" "$group" "$UNATTENDED_TERM_WAIT" "$@")" || return 1
    UNATT_STOP_ATTEMPT="$attempt"
    unattended_read_unit_stop && [[ "$UNATT_STOP_ATTEMPT" == "$attempt" && "$UNATT_STOP_PHASE" == prepared ]]
}

unattended_arm_unit_stop() {
    unattended_stop_tool verify-unit-stop "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" || return 1
    unattended_stop_tool arm-unit "$RUNTIME_DIR" "$SERVICE_ID" "$UNATT_STOP_BINDING" \
        "$UNATT_STOP_FD" "$UNATT_STOP_ATTEMPT"
}

unattended_dispatch_unit_stop() {
    unattended_stop_tool dispatch-unit "$RUNTIME_DIR" "$SERVICE_ID" "$UNATT_STOP_BINDING" \
        "$UNATT_STOP_FD" "$UNATT_STOP_ATTEMPT" "$@"
}

unattended_clear_unit_stop() {
    unattended_stop_tool clear-unit "$RUNTIME_DIR" "$SERVICE_ID" "$UNATT_STOP_BINDING" \
        "$UNATT_STOP_FD" "$UNATT_STOP_ATTEMPT"
}

unattended_withdraw_unit_stop() {
    local receipt phase=""
    if [[ "$UNATT_STOP_EXACT_WORKER" != True ]]; then
        if [[ -e "$TRANSITION_RECEIPT" || -L "$TRANSITION_RECEIPT" ]]; then
            receipt="$(unattended_read_receipt)" || return 1
            json_get "$receipt" 'sys.exit(0 if s["phase"] == "captured" and s.get("stop_attempt") == sys.argv[1] else 1)' \
                "$UNATT_STOP_ATTEMPT" || return 1
            phase=captured
        fi
        # A stop that was never armed proves that nothing was installed, so a failed check only goes into the
        # report. Publication precedes the receipt. A fresh retry can withdraw before reading the active worker.
        ACTIVE_PYTHON="${ACTIVE_PYTHON:-$VENV_PYTHON}" unattended_retire_copy "$phase" note || return 1
        if [[ -n "$phase" ]]; then
            evermatter_clear_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
                "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || return 1
            UNATT_RECEIPT_OPEN=0
        fi
    fi
    unattended_clear_unit_stop || return 1
    UNATT_STOP_ATTEMPT=""
    unattended_unlock_stop
}

unattended_read_receipt() {
    evermatter_verify_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" \
        "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT"
}

unattended_read_unit_stop() {
    local status unit binding
    status="$(unattended_stop_tool status "$RUNTIME_DIR")" || return 1
    UNATT_STOP_PHASE=""; UNATT_STOP_ATTEMPT=""; UNATT_STOP_GROUP=""; UNATT_STOP_BOOT=""; UNATT_STOP_EXACT_WORKER=False
    UNATT_STOP_WORKER=""
    [[ "$status" != null ]] || return 0
    read -r unit binding UNATT_STOP_ATTEMPT UNATT_STOP_PHASE UNATT_STOP_GROUP UNATT_STOP_BOOT UNATT_STOP_EXACT_WORKER UNATT_STOP_WORKER \
        <<<"$(json_get "$status" 'print(s.get("unit") or "plain", s.get("binding") or "none", s["attempt"], s["phase"], s["control_group"], s["boot"], s.get("exact_worker", False), (s.get("worker") or {}).get("pid", ""))')"
    [[ "$unit" == "$SERVICE_ID" ]] || return 1
    UNATT_STOP_BINDING="$(unattended_unit_binding)" || return 1
    [[ "$binding" == "$UNATT_STOP_BINDING" ]] || return 1
    evermatter_cgroup_is_usable "$UNATT_STOP_GROUP"
}

unattended_record_proved_stop() {
    local group="$1"
    "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" phase \
        --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
        --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" --phase stopped \
        --stopped-control-group "$group" || return 1
    UNATT_UNIT_STATE="stopped"
    unattended_report running
}

unattended_finish_superseded_stop() {
    UNATT_UNIT_STATE="unchanged"
    unattended_step maintenance:stop_superseded
    UNATT_NEXT="finish clearing the previous stop's receipt with: $(unattended_resume_command)"
    unattended_report running || return 1
    unattended_retire_copy superseded refuse || return 1
    if [[ -n "$UNATT_STOP_ATTEMPT" ]]; then
        unattended_clear_unit_stop || return 1
        UNATT_STOP_ATTEMPT=""
        unattended_unlock_stop
    fi
    evermatter_clear_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || return 1
    UNATT_STOP_SUPERSEDED=1
    UNATT_NEXT=""
    unattended_report completed || return 1
    echo "The interrupted stop is retired. Run a fresh refresh if needed."
}

unattended_is_previous_boot() {
    local recorded_boot="$1" current_boot
    [[ -n "$recorded_boot" ]] || return 1
    current_boot="$(</proc/sys/kernel/random/boot_id)" || return 1
    [[ -n "$current_boot" && "$recorded_boot" != "$current_boot" ]]
}

unattended_post_stop_phase() {
    "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" post-stop-phase "$1"
}

# D4c: 0 when the launcher's installed files match a digest that the rollback set records, or when no copy is
# left to retire; 3 when they match none; 1 when the check could not run. With --sync, which only a verified
# forward install may pass, the launcher is synced and its digest appended to the set before the check passes.
unattended_copy_proven() {
    local image="$RUNTIME_DIR/$UNATT_IMAGE_NAME" digest status=0 sync=()
    [[ "${1:-}" != --sync ]] || sync=(--sync)
    if [[ ! -e "$ROLLBACK_SET" && ! -L "$ROLLBACK_SET" ]]; then
        [[ ! -e "$image" && ! -L "$image" ]]
        return
    fi
    [[ -f "$ROLLBACK_SET" && ! -L "$ROLLBACK_SET" ]] || return 1
    if [[ -z "$(unattended_image_proof "$ROLLBACK_SET")" ]]; then
        # An older release's freeze-only set records no digest and never had a copy.
        [[ ! -e "$image" && ! -L "$image" ]]
        return
    fi
    digest="$(unattended_image match "$RUNTIME_DIR" "${sync[@]}")" || status=$?
    if [[ "$status" == 3 && ${#sync[@]} -gt 0 && "$digest" =~ ^[0-9a-f]{64}$ ]]; then
        printf '%s%s\n' "$UNATT_DIGEST_HEADER" "$digest" >>"$ROLLBACK_SET" && sync -- "$ROLLBACK_SET" || return 1
        status=0
    fi
    return "$status"
}

# Retire the published copy, then its rollback set, whose proof the copy's removal reads.
unattended_retire_image() {
    local version
    if [[ -e "$ROLLBACK_SET" || -L "$ROLLBACK_SET" ]]; then
        [[ -f "$ROLLBACK_SET" && ! -L "$ROLLBACK_SET" ]] || return 1
        version="$(sed -n "1s/^$UNATT_VERSION_HEADER//p" "$ROLLBACK_SET")" && [[ -n "$version" ]] || return 1
    fi
    unattended_release_reserve || return 1
    if [[ -e "$RUNTIME_DIR/$UNATT_IMAGE_NAME" || -L "$RUNTIME_DIR/$UNATT_IMAGE_NAME" ]]; then
        unattended_image clear "$RUNTIME_DIR" || return 1
    fi
    rm -f -- "$ROLLBACK_SET"
}

unattended_copy_retirement_recorded() {
    [[ "$(evermatter_transition_receipt_field "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" copy_retired 2>/dev/null)" == True ]]
}

# D4c: the one path that retires the published copy and its rollback set. $1 is the receipt's phase to record
# with the retirement, or empty when no receipt exists. $2 is `refuse` to keep the copy, the set and the receipt
# when the check fails, or `note` when this transition cannot have changed the launcher, so a failed check only
# goes into the report. The rest goes to unattended_copy_proven. Returns the check's status when it refuses.
# The caller clears the receipt afterwards; the mark lets a resume finish after a crash in between.
unattended_retire_copy() {
    local phase="$1" failure="$2" status=0
    shift 2
    if [[ -z "$phase" ]] || ! unattended_copy_retirement_recorded; then
        unattended_copy_proven "$@" || status=$?
        if [[ "$status" != 0 ]]; then
            [[ "$failure" == note ]] || return "$status"
            if [[ "$status" == 3 ]]; then
                UNATT_COPY_NOTE="the launcher's installed files match no digest that its rollback set records, so its unowned copy was retired"
            else
                UNATT_COPY_NOTE="the launcher could not be checked against its rollback set, so its unowned copy was retired"
            fi
            echo "upgrade: $UNATT_COPY_NOTE" >&2
        fi
        if [[ -n "$phase" ]]; then
            "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" phase \
                --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
                --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" --phase "$phase" \
                --copy-retired || return 1
        fi
    fi
    unattended_retire_image
}

# The check refused under a receipt while the launcher serves. Nothing changes, and the run reports the resume.
unattended_keep_copy() {
    # The serving launcher was verified. The exit path must not stop it as a failed start.
    UNATT_RECEIPT_OPEN=0
    unattended_die serving "finish the refresh with: $(unattended_resume_command)" \
        "$1; the launcher copy, its rollback set and the receipt are kept"
}

# The forward launcher serves verified. Its digest joins the rollback set, so the copy retires on proof.
unattended_finish_installed_refresh() {
    UNATT_UNIT_STATE="serving"
    unattended_retire_copy accepted refuse --sync \
        || unattended_keep_copy "the refreshed launcher's copy could not be retired on proof"
    evermatter_clear_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || return 1
    UNATT_RECEIPT_OPEN=0
    UNATT_REFRESHED=1
    unattended_unlock_operator
    echo "Launcher refreshed to $SERVING_VERSION and verified."
}

unattended_verify_ready_replacement() {
    local current replacement supervisor generation receipt_port health ready
    evermatter_service_is_stopped "$SERVICE_ID" && return 2
    current="$(managed_status 2>/dev/null || true)"
    replacement="$(json_get "$current" 'print(s.get("worker_pid") or "") if s.get("phase") == "ready" and s.get("pending") is None else None' 2>/dev/null || true)"
    if ! [[ "$replacement" =~ ^[1-9][0-9]*$ ]]; then
        evermatter_service_is_stopped "$SERVICE_ID" && return 2
        return 1
    fi
    receipt_port="$(evermatter_transition_receipt_field "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" \
        "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" port)" || return 1
    [[ "$receipt_port" == "$PORT" ]] || return 1
    [[ -x "$ACTIVE_PYTHON" ]] || return 1
    json_get "$current" '
active = s.get("active") or {}
same = active.get("python") == sys.argv[1] and active.get("version") == sys.argv[2]
sys.exit(0 if same and s.get("launcher_python") == sys.argv[3] else 1)' \
        "$ACTIVE_PYTHON" "$SERVING_VERSION" "$VENV_PYTHON" || return 1
    supervisor="$(evermatter_service_worker_pid "$SERVICE_ID")" || return 1
    [[ "$supervisor" =~ ^[1-9][0-9]*$ ]] || return 1
    generation="$(unattended_verify_unit_binding "$supervisor" "$current" "" --worker-generation)" || return 1
    evermatter_assert_listener_owned_by_worker "$PORT" "$supervisor" 1 || return 1
    health="$(curl -fsS --max-time 10 "http://127.0.0.1:$PORT/health" 2>/dev/null)" || return 1
    [[ "$(json_get "$health" 'print(s.get("version") or "")')" == "$SERVING_VERSION" ]] || return 1
    ready="$(unattended_readiness)" || return 1
    [[ "$(json_get "$ready" 'print(s.get("status") or "")')" == ready ]] || return 1
    [[ "$(unattended_mcp_status)" == 401 ]] || return 1
    unattended_stop_tool verify-unit-replacement "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" "$replacement" \
        || return 1
    [[ -n "$generation" && "$(unattended_observe_worker_generation "$supervisor")" == "$generation" ]] || return 1
    unattended_verify_unit_launcher "$supervisor" || return 1
    UNATT_VERIFIED_WORKER="$generation"
    UNATT_VERIFIED_SUPERVISOR="$supervisor"
}

unattended_supersede_ready_replacement() {
    local state proven=0
    unattended_verify_ready_replacement || return $?
    if unattended_copy_retirement_recorded; then
        evermatter_update_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
            "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" superseded || return 1
        unattended_finish_superseded_stop
        return
    fi
    if [[ -z "$UNATT_STOP_ATTEMPT" && ( -s "$ROLLBACK_SET" || -e "$RUNTIME_DIR/$UNATT_IMAGE_NAME" ) ]]; then
        unattended_read_rollback || return 1
        if [[ -n "$UNATT_IMAGE" ]]; then
            UNATT_SUPERSEDE_FAILURE="the saved launcher copy could not be compared with the serving launcher"
            state="$(unattended_image observe "$RUNTIME_DIR" "$UNATT_IMAGE")" || return 1
            if [[ "$state" == restored ]]; then
                UNATT_SUPERSEDE_FAILURE="the restored launcher could not be verified against its copy and package set"
                unattended_check_packages "$VENV_PYTHON" "$ROLLBACK_SET" &&
                    [[ "$(unattended_observe_worker_generation "$UNATT_VERIFIED_SUPERVISOR")" == "$UNATT_VERIFIED_WORKER" ]] &&
                    unattended_verify_unit_launcher "$UNATT_VERIFIED_SUPERVISOR" &&
                    unattended_record_launcher_install --rollback-install "$UNATT_ROLLBACK_VERSION" || return 1
                UNATT_RESTORED_VERSION="$UNATT_ROLLBACK_VERSION"
                unattended_finish_rollback_refresh || return 1
            fi
            UNATT_SUPERSEDE_FAILURE=""
        fi
    fi
    # D4c: decide before the receipt changes. The stop record outlives the receipt's capture until the proved
    # stop, and the install only follows that, so while it remains the transition cannot have changed the launcher.
    if [[ -n "$UNATT_STOP_ATTEMPT" ]]; then
        unattended_retire_copy superseded note || return 1
    else
        unattended_copy_proven || proven=$?
        case "$proven" in
            0) ;;
            3)
                unattended_stop_changed_launcher
                return 2
                ;;
            *) unattended_keep_copy "the serving launcher could not be checked against its rollback set" ;;
        esac
        "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" phase \
            --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
            --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" --phase superseded \
            --copy-retired || return 1
    fi
    unattended_finish_superseded_stop
}

# D4c: a verified replacement serves a launcher that matches no digest its rollback set records, and the
# receipt records no install. Stop it as a failed start (D13), so the stopped path restores the saved copy.
unattended_stop_changed_launcher() {
    echo "upgrade: the serving launcher matches no digest that its rollback set records; stopping it to restore the saved copy" >&2
    UNATT_STARTED_MAIN="$UNATT_VERIFIED_SUPERVISOR"
    unattended_cleanup_failed_refresh \
        || unattended_die "$UNATT_UNIT_STATE" "finish the refresh with: $(unattended_resume_command)" \
            "the serving launcher matches no digest that its rollback set records and could not be stopped to restore it; the launcher copy, its rollback set and the receipt are kept"
    UNATT_RESTORE_CHANGED=1
}

unattended_record_launcher_install() {
    local proof="$1" version="$2" digest packages active_version=() extra=()
    digest="$(evermatter_supervisor_revision "$VENV_PYTHON")" || return 1
    if [[ "$proof" == --rollback-install ]]; then
        active_version+=("$SERVING_VERSION")
    else
        packages="$(unattended_package_digest "$VENV_PYTHON")" || return 1
        extra+=(--packages "$packages")
    fi
    "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" phase \
        --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
        --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" --phase installed \
        --clear-cleanup-stop "${extra[@]}" "$proof" "$VENV_PYTHON" "$ACTIVE_PYTHON" "$version" "$digest" "${active_version[@]}"
}

# The digest of a launcher's own offline package list. A forward install records it, so a resume can prove
# that the launcher it accepts is the one installed. The rollback set's freeze belongs to the old launcher.
unattended_package_digest() {
    local freeze
    freeze="$(unattended_freeze "$1")" && [[ -n "$freeze" ]] || return 1
    printf '%s\n' "$freeze" | sha256sum | cut -d' ' -f1
}

unattended_check_recorded_group() {
    local receipt="$1" group="${2:-}" loaded
    if [[ -z "$group" ]]; then
        group="$(json_get "$receipt" 'print(s.get("stopped_control_group") or "")')" || return 1
    fi
    if [[ -z "$group" ]]; then
        # A freeze-only receipt from before stop reservation has no recorded group.
        [[ "${3:-}" == legacy ]] && json_get "$receipt" 'sys.exit(1 if "stop_attempt" in s else 0)'
        return
    fi
    loaded="$(systemctl --user show "$SERVICE_ID" --property ControlGroup --value)" || return 1
    [[ -z "$loaded" || "$loaded" == "$group" ]] || return 1
    evermatter_assert_cgroup_empty "$group" "$UNATT_HELPER"
}

unattended_prove_stopped_group() {
    local receipt="$1" captured
    unattended_check_recorded_group "$receipt" "${2:-}" || return 1
    captured="$(json_get "$receipt" 'print(*s["proof_pids"], sep="\n")')" || return 1
    if [[ -n "$captured" ]]; then
        evermatter_assert_service_stopped "$captured" "$PORT" "$SERVICE_ID"
    else
        # A previous boot's captured processes cannot still be present.
        evermatter_assert_listener_unbound "$PORT"
    fi
}

unattended_publish_proved_start_failure() {
    local receipt
    receipt="$(unattended_read_receipt)" || return 1
    unattended_prove_stopped_group "$receipt" "$UNATT_STOP_GROUP" || return 1
    unattended_verify_unit_binding || return 1
    UNATT_UNIT_STATE=stopped
    evermatter_publish_failed_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || return 1
    if [[ -n "$UNATT_STOP_ATTEMPT" ]]; then
        unattended_clear_unit_stop || return 1
        UNATT_STOP_ATTEMPT=""
        unattended_unlock_stop
    fi
}

unattended_cleanup_failed_refresh() {
    local current generation group receipt phase observed="$UNATT_STARTED_MAIN" before_dispatch dispatch_status=0
    UNATT_UNIT_STATE=unknown
    if evermatter_service_is_stopped "$SERVICE_ID"; then
        unattended_publish_proved_start_failure
        return
    fi
    [[ "$observed" =~ ^[1-9][0-9]*$ && "$(evermatter_service_worker_pid "$SERVICE_ID")" == "$observed" ]] || return 1
    current="$(managed_status)" || return 1
    generation="$(unattended_verify_unit_binding "$observed" "$current" "" --worker-generation)" || return 1
    evermatter_assert_listener_owned_by_worker "$PORT" "$observed" 1 || return 1
    if [[ "$(json_get "$current" 'print(s.get("phase"))')" == ready ]]; then
        UNATT_UNIT_STATE=serving
    fi
    [[ -n "$UNATT_VERIFIED_WORKER" && "$generation" == "$UNATT_VERIFIED_WORKER" ]] || return 1
    unattended_verify_unit_launcher "$observed" || return 1
    [[ "$("$ACTIVE_PYTHON" -I "$EXOMEM_MANAGED_STOP_TOOL" capability)" == supported ]] || return 1
    group="$(systemctl --user show "$SERVICE_ID" --property ControlGroup --value)" || return 1
    evermatter_cgroup_is_usable "$group" || return 1
    receipt="$(unattended_read_receipt)" || return 1
    phase="$(json_get "$receipt" 'print(s["phase"])')" || return 1
    unattended_prepare_protected_stop "$group" "$observed" "$current" \
        --exact-worker-start "${UNATT_VERIFIED_WORKER#* }" || return 1
    if ! "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" phase \
        --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
        --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" --phase "$phase" \
        --cleanup-stop "$UNATT_STOP_ATTEMPT" "$UNATT_STOP_BOOT" --observed-pid "$observed"; then
        unattended_withdraw_unit_stop || true
        return 1
    fi
    if ! unattended_arm_unit_stop; then
        # A failed arm can leave durable dispatch authority after a failed write acknowledgement.
        if unattended_read_unit_stop && [[ "$UNATT_STOP_PHASE" == prepared ]]; then
            unattended_withdraw_unit_stop || true
        else
            UNATT_UNIT_STATE=unknown
        fi
        return 1
    fi
    before_dispatch="$UNATT_UNIT_STATE"
    UNATT_UNIT_STATE=unknown
    unattended_dispatch_unit_stop || dispatch_status=$?
    case "$dispatch_status" in
        0) unattended_publish_proved_start_failure ;;
        3)
            UNATT_UNIT_STATE="$before_dispatch"
            unattended_withdraw_unit_stop || true
            return 1
            ;;
        *) return 1 ;;
    esac
}

unattended_resume_launcher_install() {
    local receipt="$1" phase="$2" install_proof="$3" unit_state=unknown version digest packages
    evermatter_service_is_stopped "$SERVICE_ID" && unit_state=stopped
    unattended_step resume:installed
    # D4c: once the receipt records the retirement, the copy and the set are gone on purpose.
    if ! json_get "$receipt" 'sys.exit(0 if s.get("copy_retired") is True else 1)'; then
        unattended_read_rollback || unattended_die "$unit_state" "restore the original rollback record and resume" \
            "the launcher rollback record is missing or invalid"
    fi
    if [[ "$unit_state" == stopped ]]; then
        if [[ "$install_proof" == rollback_install || "$phase" == starting || "$phase" == started ]]; then
            unattended_prove_stopped_group "$receipt" \
                || unattended_die unknown "inspect the unit and retry: $(unattended_resume_command)" \
                    "the installed launcher could not be proven safe to start"
        else
            evermatter_assert_stopped_resume_authority "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
                "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" \
                && unattended_check_recorded_group "$receipt" "" legacy \
                || unattended_die unknown "inspect the unit and retry: $(unattended_resume_command)" \
                    "the installed launcher could not be proven safe to start"
        fi
        unattended_verify_unit_binding \
            || unattended_die stopped "restore the loaded unit's recorded vault and state root, then resume" \
                "the stopped unit no longer matches the recorded vault binding"
        if [[ "$install_proof" == rollback_install && -n "$UNATT_IMAGE" ]]; then
            [[ "$(unattended_image check "$RUNTIME_DIR" "$UNATT_IMAGE")" == restored ]] &&
                unattended_check_packages "$VENV_PYTHON" "$ROLLBACK_SET" ||
                unattended_die stopped "restore the recorded launcher and resume" \
                    "the restored launcher no longer matches the original copy and package set"
        fi
    else
        unattended_verify_ready_replacement \
            || unattended_die unknown "retry: $(unattended_resume_command)" "the replacement worker could not be verified"
    fi
    if ! version="$(evermatter_installed_version "$VENV_PYTHON" -I)" \
        || ! digest="$(evermatter_supervisor_revision "$VENV_PYTHON")" \
        || ! json_get "$receipt" '
proof = s[sys.argv[6]]
same = proof["version"] == sys.argv[4] and s["port"] == s["target_port"]
same = same and proof.get("active_version", proof["version"]) == sys.argv[3]
same = same and proof["python"] == sys.argv[1] and proof["active_python"] == sys.argv[2]
sys.exit(0 if same and proof["digest"] == sys.argv[5] else 1)' \
            "$VENV_PYTHON" "$ACTIVE_PYTHON" "$SERVING_VERSION" "$version" "$digest" "$install_proof"; then
        unattended_die "$unit_state" "restore the recorded launcher and retry: $(unattended_resume_command)" \
            "the installed launcher could not be verified against the receipt"
    fi
    # A receipt from before the package digest proves the version and the supervisor modules alone.
    packages="$(json_get "$receipt" 'print((s.get("forward_install") or {}).get("packages", ""))')" || packages=""
    if [[ -n "$packages" && "$(unattended_package_digest "$VENV_PYTHON" || true)" != "$packages" ]]; then
        unattended_die "$unit_state" "restore the recorded launcher and retry: $(unattended_resume_command)" \
            "the installed launcher's packages changed after the recorded install"
    fi
    if [[ "$unit_state" == stopped ]]; then
        UNATT_MAIN_PID="$(json_get "$receipt" 'print(s["worker_pid"])')"
        UNATT_RECEIPT_OPEN=1
        unattended_start_and_verify
    else
        [[ "$(unattended_observe_worker_generation "$UNATT_VERIFIED_SUPERVISOR")" == "$UNATT_VERIFIED_WORKER" ]] \
            && unattended_verify_unit_launcher "$UNATT_VERIFIED_SUPERVISOR" \
            || unattended_die unknown "retry: $(unattended_resume_command)" "the replacement changed during verification"
    fi
    if [[ "$install_proof" == rollback_install ]]; then
        UNATT_RESTORED_VERSION="$version"
        unattended_finish_rollback_refresh
    fi
    unattended_finish_installed_refresh
}

unattended_finish_rollback_refresh() {
    local cause="the launcher install of $SERVING_VERSION failed"
    UNATT_UNIT_STATE="serving"
    unattended_retire_copy accepted refuse \
        || unattended_keep_copy "the restored launcher's copy could not be retired on proof"
    evermatter_clear_transition_receipt "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
        "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" || return 1
    UNATT_RECEIPT_OPEN=0
    UNATT_STEP="launcher_install"
    [[ "$UNATT_RESTORE_CHANGED" == 0 ]] || cause="the launcher that served matched no digest that its rollback set records"
    unattended_die serving "read the install error in the journal (journalctl --user -u $(unattended_unit_name)), then run again" \
        "$cause; the launcher is restored to $UNATT_RESTORED_VERSION and serving"
}

unattended_resume_unit_stop() {
    local receipt receipt_attempt receipt_phase captured capture_boot current_boot observation=0 retired=0
    [[ "$UNATT_STOP_PHASE" == dispatch-possible ]] || return 1
    unattended_lock_stop || return 1
    receipt="$(unattended_read_receipt)" || return 1
    current_boot="$(</proc/sys/kernel/random/boot_id)" || return 1
    [[ -n "$current_boot" ]] || return 1
    if [[ "$UNATT_STOP_EXACT_WORKER" == True ]]; then
        json_get "$receipt" 'sys.exit(0 if s.get("cleanup_stop") == {"attempt": sys.argv[1], "boot": sys.argv[2]} else 1)' \
            "$UNATT_STOP_ATTEMPT" "$UNATT_STOP_BOOT" || return 1
        unattended_resume_cleanup_stop "$current_boot"
        return
    fi
    receipt_attempt="$(json_get "$receipt" 'print(s.get("stop_attempt", ""))')" || return 1
    [[ "$receipt_attempt" == "$UNATT_STOP_ATTEMPT" ]] || return 1
    receipt_phase="$(json_get "$receipt" 'print(s["phase"])')" || return 1
    capture_boot="$(json_get "$receipt" 'print(s.get("captured_boot", ""))')" || return 1
    [[ "$capture_boot" == "$UNATT_STOP_BOOT" ]] || return 1
    if [[ "$receipt_phase" == superseded ]]; then
        unattended_finish_superseded_stop
        return
    fi
    [[ "$receipt_phase" == captured || "$receipt_phase" == stopped ]] || return 1
    if [[ "$UNATT_STOP_BOOT" == "$current_boot" ]]; then
        unattended_dispatch_unit_stop --observe-only || observation=$?
        case "$observation" in
            0) unattended_verify_unit_binding || return 1 ;;
            3)
                unattended_die unknown "Leave the unit and receipt as they are. Wait until you observe a queued systemd stop job, the recorded worker generation exits, or the next planned reboot finishes. Then run $(unattended_resume_command)" \
                    "systemd showed no queued stop job and the recorded worker generation was still present"
                ;;
            4) unattended_supersede_ready_replacement; return ;;
            *) return 1 ;;
        esac
        captured="$(evermatter_transition_receipt_field "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" \
            "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" proof_pids)" || return 1
        evermatter_assert_service_stopped "$captured" "$PORT" "$SERVICE_ID" || return 1
    else
        # A previous boot's intent cannot authorise a stop in this boot.
        unattended_supersede_ready_replacement || retired=$?
        [[ "$retired" == 0 ]] && return 0
        [[ "$retired" == 2 ]] || return 1
        unattended_stop_tool verify-unit-stop "$RUNTIME_DIR" "$SERVICE_ID" "$UNIT_FILE" "$VENV_PYTHON" --prior-boot \
            || return 1
        evermatter_assert_listener_unbound "$PORT" || return 1
    fi
    evermatter_assert_cgroup_empty "$UNATT_STOP_GROUP" "$UNATT_HELPER" || return 1
    unattended_record_proved_stop "$UNATT_STOP_GROUP" || return 1
    unattended_clear_unit_stop || return 1
    UNATT_STOP_ATTEMPT=""
    unattended_unlock_stop
}

unattended_retire_cleanup_stop() {
    local current="${1:-}" supervisor held=0
    if [[ -n "$current" ]] && json_get "$current" '
sys.exit(0 if s.get("phase") == "cleanup-held" and s.get("worker_pid") == 0 and s.get("pending") is None else 1)'; then
        supervisor="$(evermatter_service_worker_pid "$SERVICE_ID")" || return 1
        [[ "$supervisor" =~ ^[1-9][0-9]*$ ]] || return 1
        unattended_verify_unit_binding "$supervisor" "$current" "$UNATT_STOP_ATTEMPT" || return 1
        held=1
    else
        unattended_verify_ready_replacement || return 1
    fi
    unattended_clear_unit_stop || return 1
    UNATT_STOP_ATTEMPT=""
    unattended_unlock_stop
    if [[ "$held" == 1 ]]; then
        unattended_step resume:cleanup_hold
        unattended_wait_ready_status >/dev/null \
            || unattended_die unknown "retry: $(unattended_resume_command)" \
                "the replacement did not report ready after the cleanup hold was released"
    fi
}

unattended_resume_cleanup_stop() {
    local current_boot="$1" current supervisor observation=0
    if [[ "$UNATT_STOP_BOOT" != "$current_boot" ]]; then
        if ! evermatter_service_is_stopped "$SERVICE_ID"; then
            unattended_retire_cleanup_stop
            return
        fi
    else
        unattended_dispatch_unit_stop --observe-only || observation=$?
        if [[ "$observation" == 4 ]]; then
            current="$(managed_status)" || return 1
            unattended_retire_cleanup_stop "$current"
            return
        elif [[ "$observation" == 3 ]]; then
            current="$(managed_status)" || return 1
            [[ -n "$UNATT_STOP_WORKER" && "$(json_get "$current" 'print(s.get("worker_pid"))')" == "$UNATT_STOP_WORKER" ]] || return 1
            supervisor="$(evermatter_service_worker_pid "$SERVICE_ID")" || return 1
            [[ "$supervisor" =~ ^[1-9][0-9]*$ ]] || return 1
            unattended_verify_unit_binding "$supervisor" "$current" || return 1
            unattended_dispatch_unit_stop --resume || return 1
        else
            [[ "$observation" == 0 ]] || return 1
        fi
    fi
    unattended_publish_proved_start_failure
}

# D5: the maintenance. $1 is `fresh` after the preconditions, or `resume` for a stop an earlier run made.
unattended_maintenance() {
    local mode="$1" group captured installed current receipt receipt_phase install_proof captured_boot
    local retired=0 stop_status=0 preparation=0 image_state=ready
    unattended_lock_operator || unattended_die unchanged "retry after the other managed operation finishes" \
        "another managed operator holds the unit binding"
    unattended_read_unit_stop || unattended_die unknown "finish the recorded managed operation before refreshing the launcher" \
        "could not verify the current unit stop reservation"
    if [[ "$mode" == "fresh" ]]; then
        unattended_require_fresh_stop
        current="$(managed_status)" && json_get "$current" '
import sys
active = s.get("active") or {}
ready = s.get("phase") == "ready" and s.get("pending") is None
same = active.get("python") == sys.argv[1] and active.get("version") == sys.argv[2]
sys.exit(0 if ready and same else 1)' "$ACTIVE_PYTHON" "$SERVING_VERSION" \
            || unattended_die unchanged "run the refresh again so it checks the current worker and backup" \
                "the serving release changed before the stop"
        [[ "$(evermatter_service_worker_pid "$SERVICE_ID")" == "$UNATT_MAIN_PID" ]] \
            || unattended_die unchanged "run the refresh again so it checks the current supervisor" \
                "the supervisor changed before the stop"
        STATUS="$current"
        unattended_verify_unit_binding "$UNATT_MAIN_PID" "$current" \
            || unattended_die unchanged "check the loaded unit and rerun the backup" \
                "the running service no longer matches the backed-up vault binding"
        unattended_verify_unit_launcher "$UNATT_MAIN_PID" \
            || unattended_die unchanged "restore the loaded unit's Python import settings and retry" \
                "the running supervisor does not prove that it imported the installed launcher"
        # The cgroup proves the stop afterwards, and it is gone by then. A value that cannot prove it stops nothing.
        unattended_step precondition:control_group
        group="$(systemctl --user show "$SERVICE_ID" --property ControlGroup --value 2>/dev/null || true)"
        evermatter_cgroup_is_usable "$group" \
            || unattended_die unchanged "check the unit with: systemctl --user show $SERVICE_ID --property ControlGroup" \
                "the unit's control group could not be read (got '$group'), so the stop could not be proven; nothing was stopped"
        # The preconditions proved that the serving worker supports stop reservation.
        unattended_step precondition:stop_reservation
        unattended_prepare_protected_stop "$group" "$UNATT_MAIN_PID" "$STATUS" || preparation=$?
        [[ "$preparation" != 2 ]] || unattended_defer \
            "the serving worker's background work did not end within the wait: ${UNATT_STOP_HOLD:-no work was named}"
        [[ "$preparation" == 0 ]] || unattended_die unchanged "check the loaded stop helper and serving worker, then run again" \
            "could not verify stop reservation for the serving unit"
    fi
    unattended_step maintenance:receipt
    if [[ "$mode" == "fresh" ]]; then
        # Kept beside the runtime records, not in the scratch directory, so a resume can still roll back. Its
        # first line records the launcher's release, which the resume reads back below.
        unattended_image publish "$UNATT_SCRATCH" "$RUNTIME_DIR" && unattended_reserve_recovery \
            || unattended_die unchanged "check space in the managed runtime and retry" "could not save the launcher rollback set"
        evermatter_create_transition_receipt "$VENV_PYTHON" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
            "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" "$PORT" "$UNATT_MAIN_PID" "$LISTENER_PIDS_BEFORE" \
            "$UNATT_STOP_ATTEMPT" "$UNATT_STOP_BOOT" \
            || unattended_die unchanged "" "the transition receipt could not be created"
        UNATT_RECEIPT_OPEN=1
        unattended_step stop
        echo "Stopping $SERVICE_ID (main process $UNATT_MAIN_PID) for the launcher refresh..."
        unattended_arm_unit_stop || unattended_die unknown "" "could not record dispatch authority for the stop"
        unattended_dispatch_unit_stop || stop_status=$?
        if [[ "$stop_status" == 3 ]]; then
            unattended_withdraw_unit_stop || unattended_die unknown "" "could not withdraw the rejected stop reservation"
            unattended_die unchanged "wait for the conflicting systemd job to finish, then run again" \
                "systemd rejected the protected stop before queuing it"
        fi
        [[ "$stop_status" == 0 ]] || unattended_die unknown \
            "inspect the unit and finish the recorded stop with: $(unattended_resume_command)" \
            "systemd did not confirm the protected stop"
        captured="$(evermatter_transition_receipt_field "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" \
            "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" proof_pids)"
        evermatter_assert_service_stopped "$captured" "$PORT" "$SERVICE_ID" \
            || unattended_die unknown "" "the stop could not be proven: the main process or the listener remains"
        evermatter_assert_cgroup_empty "$group" "$UNATT_HELPER" \
            || unattended_die unknown "" "the unit's cgroup still holds processes after the stop"
        unattended_record_proved_stop "$group" || unattended_die unknown "" "could not record the proved stop"
        unattended_clear_unit_stop || unattended_die stopped "" "the stopped unit's reservation could not be cleared"
        UNATT_STOP_ATTEMPT=""
        unattended_unlock_stop
    else
        unattended_step resume:authority
        if [[ -n "$UNATT_STOP_ATTEMPT" ]]; then
            unattended_step stop
            unattended_resume_unit_stop || unattended_die unknown "inspect the unit and retry: $(unattended_resume_command)" \
                "the recorded protected stop could not be proven"
            [[ "$UNATT_STOP_SUPERSEDED" == 0 ]] || return 0
        fi
        receipt="$(unattended_read_receipt)" || receipt='{}'
        read -r receipt_phase install_proof captured_boot < <(json_get "$receipt" '
proof = next((name for name in ("forward_install", "rollback_install") if name in s), "none")
print(s.get("phase", "missing"), proof, s.get("captured_boot", ""))')
        if [[ "$install_proof" != none ]]; then
            unattended_resume_launcher_install "$receipt" "$receipt_phase" "$install_proof"
            return
        fi
        if [[ "$receipt_phase" == superseded ]]; then
            unattended_finish_superseded_stop || unattended_die unchanged "retry: $(unattended_resume_command)" \
                "the retired stop receipt could not be cleared"
            return 0
        fi
        if [[ "$receipt_phase" == starting || "$receipt_phase" == started || "$receipt_phase" == accepted ]] \
            || { unattended_post_stop_phase "$receipt_phase" && unattended_is_previous_boot "$captured_boot"; }; then
            unattended_supersede_ready_replacement || retired=$?
            [[ "$retired" == 0 ]] && return 0
            [[ "$retired" == 2 ]] || unattended_die unknown "retry: $(unattended_resume_command)" \
                "${UNATT_SUPERSEDE_FAILURE:-the replacement worker could not be verified}"
        fi
        UNATT_UNIT_STATE="unknown"
        evermatter_assert_stopped_resume_authority "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" "$BINDING_PATH" \
            "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" \
            || unattended_die unknown "inspect the receipt at $TRANSITION_RECEIPT and the unit; once the unit and its listeners are stopped, run: $(unattended_resume_command)" \
                "the stopped transition could not be proven safe to resume"
        unattended_check_recorded_group "$receipt" "" legacy \
            || unattended_die unknown "inspect the unit and retry: $(unattended_resume_command)" \
                "the stopped transition could not be proven safe to resume"
        UNATT_UNIT_STATE="stopped"
        unattended_verify_unit_binding \
            || unattended_die stopped "restore the loaded unit's recorded vault and state root, then resume" \
                "the stopped unit no longer matches the recorded vault binding"
        UNATT_RECEIPT_OPEN=1
        UNATT_MAIN_PID="$(evermatter_transition_receipt_field "$UNATT_HELPER" "$TRANSITION_RECEIPT" "$SERVICE_ID" \
            "$BINDING_PATH" "$MANAGED_STATE_ROOT" "$VAULT" "$PORT" worker_pid)"
        unattended_read_rollback || unattended_die stopped "restore the original rollback record and resume" \
            "the launcher rollback record is missing or invalid at $ROLLBACK_SET"
        if [[ -n "$UNATT_IMAGE" ]]; then
            image_state="$(unattended_image check "$RUNTIME_DIR" "$UNATT_IMAGE")" \
                || unattended_die stopped "restore the original private copy and resume" "the saved launcher copy is missing or changed"
            if [[ "$UNATT_RESTORE_CHANGED" == 1 ]]; then
                # The launcher that served matches no recorded digest. Restore the copy; never install over it.
                echo "Restoring the saved launcher copy over the launcher that matched no recorded digest..."
                image_state=rollback
            elif [[ "$image_state" == ready ]] && ! unattended_reserve_recovery; then
                image_state=rollback
            fi
        fi
    fi
    unattended_step maintenance:backup_files
    cp -p "$BINDING_PATH" "$BINDING_PATH.before-maintenance"
    cp -p "$UNIT_FILE" "$UNIT_FILE.before-maintenance"

    unattended_step launcher_install
    [[ "$UNATT_RESTORE_CHANGED" == 1 ]] || echo "Installing $LAUNCHER_REQUIREMENT into the stopped launcher..."
    if [[ "$image_state" == ready ]] && unattended_install_launcher --refresh-package exomem \
        && installed="$(evermatter_installed_version "$VENV_PYTHON" -I || true)" \
        && evermatter_assert_install_applied "$LAUNCHER_REQUIREMENT" "$UNATT_ROLLBACK_VERSION" "$installed" "$SERVING_VERSION"; then
        unattended_release_reserve || return 1
        unattended_record_launcher_install --forward-install "$installed" \
            || unattended_die stopped "" "the installed launcher's identity could not be recorded"
        unattended_start_and_verify
    else
        [[ "$UNATT_RESTORE_CHANGED" == 1 ]] \
            || echo "Launcher install failed; reinstalling ${UNATT_ROLLBACK_VERSION:-the recorded set} from the local rollback set, offline..." >&2
        unattended_release_reserve || return 1
        unattended_step launcher_install_rollback
        unattended_install_rollback >/dev/null \
            || unattended_die stopped "check the private rollback set as docs/managed-service-upgrades.md describes, then run: $(unattended_resume_command)" \
                "the launcher install failed and offline recovery of ${UNATT_ROLLBACK_VERSION:-the recorded set} failed too"
        UNATT_RESTORED_VERSION="$(evermatter_installed_version "$VENV_PYTHON" -I || true)"
        [[ -n "$UNATT_RESTORED_VERSION" && "$UNATT_RESTORED_VERSION" == "$UNATT_ROLLBACK_VERSION" ]] \
            || unattended_die stopped "restore the recorded launcher and resume" "the restored launcher version could not be verified"
        unattended_record_launcher_install --rollback-install "$UNATT_RESTORED_VERSION" \
            || unattended_die stopped "" "the restored launcher's identity could not be recorded"
        unattended_start_and_verify
        unattended_finish_rollback_refresh
    fi
    unattended_finish_installed_refresh
}

# Everything an unattended run does before it stages the target: read the triggers, prove the
# preconditions, refresh the launcher when one is due, and wait for the full warm.
unattended_run() {
    UNATT_ACTIVE=1
    UNATT_STEP="start"; UNATT_UNIT_STATE="unchanged"; UNATT_NEXT=""; UNATT_TRIGGERS=""
    [[ "$RESUME_STOPPED_TRANSITION" == 0 ]] || UNATT_UNIT_STATE="unknown"
    UNATT_REFRESHED=0; UNATT_IMAGE=""; UNATT_ROLLBACK_VERSION=""; UNATT_ROLLBACK_CACHE=""; UNATT_RESTORED_VERSION=""; UNATT_WARM=""
    UNATT_SCRATCH=""; UNATT_BACKUP_SCRATCH=""; UNATT_MAIN_PID=0; UNATT_RECEIPT_OPEN=0; UNATT_LAUNCHER_LOCK=""; UNATT_LAUNCHER_LOCK_READ=0
    UNATT_STARTED_MAIN=0; UNATT_VERIFIED_WORKER=""
    UNATT_OPERATOR_FD=""; UNATT_STOP_FD=""; UNATT_STOP_ATTEMPT=""; UNATT_STOP_BINDING=""
    UNATT_STOP_PHASE=""; UNATT_STOP_GROUP=""; UNATT_STOP_BOOT=""; UNATT_STOP_EXACT_WORKER=False; UNATT_STOP_WORKER=""
    UNATT_STOP_SUPERSEDED=0; UNATT_REFRESH_DEFERRED=0; UNATT_COPY_NOTE=""; UNATT_RESTORE_CHANGED=0
    UNATT_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    ACTIVE_PYTHON=""; SERVING_VERSION=""; LISTENER_PIDS_BEFORE=""
    PORT="$(evermatter_service_port "$UNIT_FILE")"
    TRANSITION_RECEIPT="$(evermatter_launcher_receipt_path "$UNATT_HELPER" "$RUNTIME_DIR")" \
        || die "could not resolve launcher recovery in the managed runtime"
    LEGACY_TRANSITION_RECEIPT="$(evermatter_transition_receipt_path "$SERVICE_ID" || true)"
    ROLLBACK_SET="$RUNTIME_DIR/$UNATT_RECORD_NAME"
    UNATT_DEFERRED_SINCE="$(unattended_previous_deferral)"
    trap unattended_exit EXIT
    trap 'unattended_signalled TERM 143' TERM
    trap 'unattended_signalled INT 130' INT
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        unattended_lock_operator && unattended_release_reserve || die "could not release the reserved recovery space"
    fi
    unattended_report running || die "the report could not be written to $RUNTIME_DIR"
    UNATT_SCRATCH="$(mktemp -d "$RUNTIME_DIR/$UNATT_SCRATCH_TEMPLATE")"

    local extras active_record
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        # The unit may still be stopped. Read the serving release from its last accepted record.
        active_record="$(cat "$RUNTIME_DIR/active.json" 2>/dev/null || echo '{}')"
        SERVING_VERSION="$(json_get "$active_record" 'print(s.get("version") or "")')" || SERVING_VERSION=""
        ACTIVE_PYTHON="$(json_get "$active_record" 'print(s.get("python") or "")')" || ACTIVE_PYTHON=""
        [[ -n "$SERVING_VERSION" ]] || unattended_die unknown "" "the serving release is not recorded in $RUNTIME_DIR/active.json"
        [[ -x "$ACTIVE_PYTHON" ]] \
            || unattended_die unknown "" "the serving release's interpreter in $RUNTIME_DIR/active.json is missing: $ACTIVE_PYTHON"
        # Both environments can symlink the same base interpreter. Compare their directories.
        [[ -f "${ACTIVE_PYTHON%/bin/*}/pyvenv.cfg" && ! "${ACTIVE_PYTHON%/bin/*}" -ef "${VENV_PYTHON%/bin/*}" ]] \
            || unattended_die unknown "restore the active release record and retry" \
                "the recorded worker needs its own environment to inspect the launcher"
        UNATT_HELPER=unattended_worker_python
    fi
    VAULT="$(evermatter_unit_env_value "$UNIT_FILE" EVERMATTER_VAULT_PATH "$UNATT_HELPER")" || VAULT=""
    BINDING_PATH="$(evermatter_service_binding_path "$UNIT_FILE" "$UNATT_HELPER")" || BINDING_PATH=""
    MANAGED_STATE_ROOT="$(evermatter_select_service_state_root "$UNIT_FILE" "$UNATT_HELPER" "")" || MANAGED_STATE_ROOT=""
    [[ -n "$VAULT" && -n "$BINDING_PATH" && -n "$MANAGED_STATE_ROOT" ]] \
        || unattended_die unchanged "check EVERMATTER_VAULT_PATH and EVERMATTER_STATE_ROOT in the service environment" \
            "the vault or the state root could not be read from the service environment"
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        unattended_lock_operator || unattended_die unchanged "retry after the other managed operation finishes" \
            "another managed operator holds the unit binding"
        "$UNATT_HELPER" "$EXOMEM_TRANSITION_RECEIPT_TOOL" adopt-legacy \
            --path "$TRANSITION_RECEIPT" --service-id "$SERVICE_ID" --binding-path "$BINDING_PATH" \
            --state-root "$MANAGED_STATE_ROOT" --vault "$VAULT" --target-port "$PORT" \
            --legacy-path "$LEGACY_TRANSITION_RECEIPT" \
            || unattended_die unknown "inspect the launcher recovery receipt and retry: $(unattended_resume_command)" \
                "the launcher recovery receipt could not be confirmed"
    fi
    unattended_read_unit_stop || unattended_die unknown "finish the recorded managed operation before refreshing the launcher" \
        "could not verify the current unit stop reservation"
    if [[ "$UNATT_STOP_PHASE" == prepared ]]; then
        unattended_lock_operator && unattended_lock_stop \
            || unattended_die unchanged "retry after the other managed operation finishes" "the prepared stop is still owned"
        unattended_read_unit_stop && [[ "$UNATT_STOP_PHASE" == prepared ]] && \
            unattended_withdraw_unit_stop \
            || unattended_die unknown "finish the recorded stop with: $(unattended_resume_command)" \
                "the recorded stop could not be withdrawn. Finish the refresh with $(unattended_resume_command)"
        if [[ ! -e "$TRANSITION_RECEIPT" ]]; then
            RESUME_STOPPED_TRANSITION=0
            UNATT_UNIT_STATE="unchanged"
        fi
        unattended_unlock_operator
    elif [[ "$UNATT_STOP_PHASE" == dispatch-possible ]]; then
        UNATT_UNIT_STATE="unknown"
        [[ "$RESUME_STOPPED_TRANSITION" == 1 ]] || unattended_die unknown "finish the recorded stop with: $(unattended_resume_command)" \
            "systemd may already be processing the recorded stop"
    fi
    WARM_BUDGET="$(unattended_cold_start_window "$UNATT_HELPER")" \
        || unattended_die "$UNATT_UNIT_STATE" "check EVERMATTER_COLD_START_SECONDS in the service environment" \
            "the cold-start window could not be read"
    extras="$(evermatter_profile_extras "$UNATT_HELPER" "$PROFILE")" \
        || unattended_die "$UNATT_UNIT_STATE" "pass a profile the operator knows" "the profile '$PROFILE' has no extras table entry"
    if [[ "$RESUME_STOPPED_TRANSITION" == 1 ]]; then
        UNATT_TRIGGERS="resume"
        LAUNCHER_REQUIREMENT="exomem${extras:+[$extras]}==$SERVING_VERSION"
        unattended_maintenance resume
        [[ "$UNATT_STOP_SUPERSEDED" == 0 ]] || return 0
        unattended_wait_full_warm
        return 0
    fi
    unattended_step precondition:status
    STATUS="$(managed_status)" \
        || unattended_die unchanged "check the supervisor with: $VENV_PYTHON -m exomem.service_upgrade --runtime-dir $RUNTIME_DIR --status" \
            "the supervisor's status could not be read"
    # An earlier handoff needs explicit recovery. Report its current proof and next step before staging.
    if [[ "$(json_get "$STATUS" 'print(s.get("phase"))' 2>/dev/null || true)" == "recovery-required" ]]; then
        UNATT_STEP="pending_handoff"
        managed_failure "an earlier handoff waits for recovery"
    fi
    unattended_triggers
    if [[ -z "$UNATT_TRIGGERS" ]]; then
        echo "No launcher refresh is due; staging the release without stopping the unit."
        return 0
    fi
    echo "Launcher refresh due: $UNATT_TRIGGERS"
    SERVING_VERSION="$(json_get "$STATUS" 'print((s.get("active") or {}).get("version") or "")')" || SERVING_VERSION=""
    LAUNCHER_REQUIREMENT="exomem${extras:+[$extras]}==$SERVING_VERSION"
    unattended_preconditions
    [[ "$UNATT_REFRESH_DEFERRED" == 0 ]] || return 0
    unattended_maintenance fresh
    unattended_wait_full_warm
}

# The run is complete: the target is staged and handed off, or the run did all that was asked. $1, when
# given, is a note that leads the report's detail.
unattended_complete() {
    [[ -z "${1:-}" ]] || UNATT_DETAIL="$1${UNATT_DETAIL:+; $UNATT_DETAIL}"
    UNATT_STEP="complete"
    UNATT_UNIT_STATE="serving"
    unattended_report completed || echo "upgrade: the unattended report could not be written to $RUNTIME_DIR" >&2
    UNATT_ACTIVE=0
}

# After a handoff the supervisor may still run a launcher that predates the vault's state. Say so, so the
# operator is not surprised by the next upgrade. Sets UNATT_DETAIL for the report of an unattended run.
managed_blocker_notice() {
    local blocker
    blocker="$(json_get "$(managed_status 2>/dev/null || true)" 'print(s.get("upgrade_blocker") or "")' 2>/dev/null || true)"
    [[ -n "$blocker" ]] || return 0
    UNATT_DETAIL="the supervisor still runs a launcher older than the vault's state; the next unattended install restarts the unit once to refresh it"
    echo "Note: $UNATT_DETAIL (bash scripts/upgrade.sh --unattended)."
}
