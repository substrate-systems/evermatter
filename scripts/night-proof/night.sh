#!/usr/bin/env bash
set -euo pipefail
umask 077
H=$(cd "$(dirname "$0")" && pwd -P)
cd "$H"
mode=${1:-watch}
V=${2:-}
[[ "$V" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo VERSION_REQUIRED; exit 2; }
R=$H/release-$V
PY=$R/bin/python
TOOL=$H/tool/replay_service.py
WORK=$H/night
OUT=$H/night.out
PROFILE=${NIGHT_PROFILE:-desktop}
if [[ -f $H/local.env ]]; then
  source "$H/local.env"
fi
export TZ=${NIGHT_TIMEZONE:-UTC}
HARN=${NIGHT_HARNESS:-"$HOME/.local/bin/harness"}


say() { printf '%s %s\n' "$(date +%T)" "$*"; }
go() { grep -q '^GO' "${NIGHT_GO:?Set NIGHT_GO}" 2>/dev/null || { say WaitingForCoordinatorGO; exit 2; }; }
disk() { df -BM --output=avail "$H" | awk 'NR==2 {sub(/M$/,""); print $1}'; }
space() {
  local need=$(($1 + FLOOR)) available
  available=$(disk)
  [[ $available -ge $need ]] || { say "DiskHeadroom ${available} MiB or ${need} MiB required"; exit 2; }
}
admit() { "$HARN" resources admit --allowance "$1" --disk "$H=$2"; }
drop() { python3 -IB "$TOOL" drop --work "$1"; }
now() { date +%s; }
# No timer and no unit: the coordinator removes the copy with `night.sh expire` after the last piece.
expiry() { say "REMOVE THE COPY by ${NIGHT_EXPIRE_BY:-the cleanup deadline}: $H/night.sh expire $V"; }
verify() { python3 -IB "$H/prepare.py" verify "$V"; }
inputs() {
  : "${STATE:?Set NIGHT_STATE}" "${VAULT:?Set NIGHT_VAULT}" "${REQUESTS:?Set NIGHT_REQUESTS}"
  [[ -s "$REQUESTS" && -r "$STATE/collections.sqlite" && -d "$VAULT" ]] || { say SnapshotOrRequestsMissing; exit 2; }
  params=(--release "$R" --version "$V" --install-key "$install_key" --requests "$REQUESTS"
          --state "$STATE" --vault "$VAULT" --work "$WORK" --low "$FLOOR")
}
counts() { python3 -IB "$H/count.py" "$WORK" "$@"; }

case "$mode" in
  watch)
    [[ ! -f $OUT ]] || tail -16 "$OUT"
    counts
    exit $?;;
  stop)
    touch "$H/cancel"  # a start that still waits for its hour ends
    [[ -d $WORK ]] || { say NoReplayStarted; exit 0; }
    touch "$WORK/stop"
    say STOP_REQUESTED
    exit 0;;
  expire)
    for folder in "$WORK" "$H/rehearsal-work"; do
      [[ -d "$folder" ]] || continue
      touch "$folder/stop"
      timeout 180 bash -c 'until python3 -IB "$1" drop --work "$2"; do sleep 5; done' _ "$TOOL" "$folder"
      rm -rf -- "$folder/failed-start"
    done
    if [[ $PROFILE = laptop ]]; then
      for file in "$H/requests.jsonl" "$H/requests.incoming"; do
        [[ ! -e $file ]] || unlink "$file"
      done
    fi
    say EXPIRED
    exit 0;;
esac

go
NIGHT_START=$(date -d "${NIGHT_START_AT:?Set NIGHT_START_AT}" +%s)
NIGHT_END=$(date -d "${NIGHT_END_AT:?Set NIGHT_END_AT}" +%s)
CUT=$(date -d "${NIGHT_CUTOFF_AT:?Set NIGHT_CUTOFF_AT}" +%s)
FLOOR=${NIGHT_DISK_FLOOR_MIB:?Set NIGHT_DISK_FLOOR_MIB}
STATE=${NIGHT_STATE:-}
VAULT=${NIGHT_VAULT:-}
REQUESTS=${NIGHT_REQUESTS:-}
[[ $(now) -lt $CUT ]] || { say NightWindowEnded; exit 2; }
exec 9>"$H/controller.lock"

case "$mode" in
  arm) expiry;;
  prepare)
    flock -n 9 || { say NightControllerBusy; exit 2; }
    exec > >(tee -a "$OUT") 2>&1
    expiry
    space "${NIGHT_PREPARE_RESERVE_MIB:-12000}"
    admit 3 12
    if [[ ! -f $H/release-$V.json ]]; then
      if [[ -n ${NIGHT_PROOF_WHEELS:-} ]]; then
        python3 -IB "$H/prepare.py" install-proof "$V" "$NIGHT_PROOF_WHEELS"
      else
        python3 -IB "$H/prepare.py" install "$V"
      fi
    fi
    install_key=$(verify)
    inputs
    until=$(( $(now) + 5400 ))
    (( until < CUT )) || until=$CUT
    "$PY" -IB "$TOOL" prepare "${params[@]}" --until "$until";;
  rehearse)
    exec 8>"$H/rehearsal.lock"
    flock -n 8 || { say RehearsalAlreadyActive; exit 2; }
    exec > >(tee -a "$H/rehearsal.out") 2>&1
    expiry
    admit 5 1
    fixture=${NIGHT_REHEARSAL_FIXTURE:?Set NIGHT_REHEARSAL_FIXTURE}
    WORK=$H/rehearsal-work
    STATE=$(find "$fixture/made/state" -maxdepth 1 -name 'vault-*' -type d -print -quit)
    VAULT=$fixture/made/vault
    REQUESTS=$fixture/requests.jsonl
    install_key=$(verify)
    inputs
    [[ ! -e $WORK/stop ]] || unlink "$WORK/stop"
    trap 'drop "$WORK"' EXIT
    until=$(( $(now) + 1200 ))
    "$PY" -IB "$TOOL" prepare "${params[@]}" --until "$until"
    "$PY" -IB "$TOOL" run "${params[@]}" --until "$until" --rehearsal
    if counts --rehearsal; then say REHEARSAL_PASSED; else say REHEARSAL_FAILED; exit 1; fi;;
  start)
    # The desktop has a reserved four-hour window. A laptop start is an immediate fallback.
    [[ -f $WORK/prepared.json ]] || { say PrepareThisReleaseAndCopyFirst; exit 2; }
    flock -n 9 || { say NightControllerBusy; exit 2; }
    [[ ! -e $H/cancel ]] || unlink "$H/cancel"
    [[ ! -e $WORK/stop ]] || unlink "$WORK/stop"
    minutes=${3:-0}
    [[ "$minutes" =~ ^(0|[1-9][0-9]{0,2})$ ]] || { say PieceMinutesRequired; exit 2; }
    if [[ $PROFILE = desktop ]] && (( $(now) < NIGHT_START )); then
      say "WAITS until $(date -d "@$NIGHT_START" +'%H:%M %Z') in this process"
      while (( (remaining = NIGHT_START - $(now)) > 0 )); do
        [[ ! -e $H/cancel ]] || { say CANCELLED; exit 0; }
        sleep "$((remaining < 20 ? remaining : 20))"
      done
      [[ ! -e $H/cancel ]] || { say CANCELLED; exit 0; }
    fi
    flock -u 9
    exec "$H/night.sh" piece "$V" "$minutes";;
  piece)
    flock -n 9 || { say NightControllerBusy; exit 2; }
    exec >>"$OUT" 2>&1
    install_key=$(verify)
    if [[ -s $WORK/prepared.json ]]; then
      mapfile -t sources < <(python3 -IB -c 'import json,sys; print(*(item[0] for item in json.load(open(sys.argv[1]))["source"][:2]),sep="\n")' "$WORK/prepared.json")
      STATE=${sources[0]}
      VAULT=${sources[1]}
    fi
    inputs
    space "${NIGHT_PIECE_RESERVE_MIB:-4000}"
    until=$CUT
    [[ $PROFILE = laptop ]] || until=$NIGHT_END
    minutes=${3:-0}
    (( ! minutes || $(now) + 60 * minutes >= until )) || until=$(( $(now) + 60 * minutes ))
    (( until - $(now) >= 90 )) || { say NightWindowEnded; exit 2; }
    needed=$((until - $(now) + 70))
    say "PIECE $V until $(date -d "@$until" +'%d %H:%M %Z')"
    # Run inside a bounded scope at its inherited ordinary weight. The reservation leaves with the piece.
    # A machine that is busy at the start refuses the run after two minutes. Ask again while there is time for a piece.
    primary=0
    while ! counts >/dev/null; do
      primary=0
      "$HARN" resources run --alone 'Read parity on the prepared snapshot' --for "${needed}s" --wait 2m \
        --allowance 8 --disk "$H=6" -- "$PY" -IB "$TOOL" run "${params[@]}" --until "$until" || primary=$?
      (( primary )) && [[ ! -e $WORK/stop ]] && (( until - $(now) > 300 )) || break
      say "PIECE_AGAIN in ${NIGHT_AGAIN_SECONDS:-30} s, the run ended with $primary"
      sleep "${NIGHT_AGAIN_SECONDS:-30}"
      [[ ! -e $WORK/stop ]] || break
      needed=$((until - $(now) + 70))
    done
    if [[ $(disk) -lt $FLOOR ]]; then
      counts || true
      drop "$WORK"
      say DiskFloorReached
      exit 2
    fi
    if counts && [[ ! -e $WORK/stop ]] && (( until - $(now) > 480 )); then
      needed=$((until - $(now) + 70))
      "$HARN" resources run --alone 'Read parity search and recall on the prepared snapshot' --for "${needed}s" --wait 2m \
        --allowance 12 --disk "$H=6" -- "$PY" -IB "$TOOL" run "${params[@]}" --until "$until" --secondary || say SecondaryIncomplete
      counts
    else
      if counts >/dev/null; then
        say PIECE_PRIMARY_TARGET_MET
        exit 0
      fi
      say "PIECE_PRIMARY_PENDING replay_exit $primary"
      exit 1
    fi;;
  *) say "Use prepare, rehearse, start, watch, stop or expire"; exit 2;;
esac
