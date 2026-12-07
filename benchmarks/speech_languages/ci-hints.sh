#!/usr/bin/env bash
# The speech vocabulary hints evaluation, or the catalogue timing, on a GitHub-hosted runner
# (heavy-media.yml, suite speech-hints). Benches and evals run on GitHub Actions, not on local
# machines. Not for local use.
#
# Usage: ci-hints.sh RUNS_DIR
#   RUNS_DIR receives the run files, the pack report, the score and suite.json; the workflow
#   uploads it as the speech-hints-runs artifact.
#
# Environment (defaults in brackets):
#   WORKTREE   checkout under test                          [this script's repository]
#   CASE_SET   hints-members | hints-dev | hints-heldout | hints-timing     (required)
#   ENGINE     faster-whisper | onnx                        (required for hints-members, hints-dev and hints-heldout; hints.py checks the name)
#   ONLY       space-separated case ids, call ids or kind:<kind> (term, member, language, noise); builds and
#              decodes only those. Shard by whole calls: the catalogue layer reads a call's earlier excerpts
#              from the same run. `kind:language kind:noise` names the bilingual and noise-only cases.
#   ARMS       space-separated arm names (none, true, vocabulary-scoped, true+distractors, distractors);
#              decodes only those — `none` always decodes — and the automatic layers never run, so a subset
#              needs no members stage                                  [unset: every arm]
#   MEMBERS    true: decode only the no-hints arm of the term and member cases — the members stage of a
#              hints-heldout dispatch; its run files seed the held-out shards   [false]
#   SEED_DIR   folders of members-stage run files; their decodes feed the channel priors, never a case's
#              own no-hints arm                                            [$ROOT/seed]
#   DISTRACTOR_SEEDS  each distractor-bearing arm decodes once per fixed draw, this many draws [1]
#   THREADS    fixed CPU thread count                       [4]
#   MODEL      faster-whisper model name                    [large-v3]
#   DECODE_MINUTES  stop decoding after this long, then score what ran [320]
#   ROOT       corpus cache, FLEURS cache and built cases   [/tmp/speech-hints]
#   PY         python with the media extra                  [$WORKTREE/.venv/bin/python]
#   XDG_STATE_HOME                                          [$RUNS_DIR/xdg-state]
#
# hints-members builds the cases of the calls named in ONLY (development calls and the channel members),
# decodes only their no-hints arm on the chosen engine, and writes no score. Its run files seed the hints-dev
# shards: a channel's prior reads what a no-hints decode of each member spelled right, so run it first.
# hints-dev builds the development cases of hints-dev.json (never the held-out list), writes the
# packing report (no decode), decodes every arm of every case on the chosen engine — each case's `none`
# arm in the same job as its other arms — and scores. It refuses to start decoding when a channel's member
# decodes are not in SEED_DIR.
# hints-heldout builds the held-out list's cases — `hints.py build --set heldout` passes the frozen
# protocol file explicitly — then runs like hints-dev; its members stage is the same dispatch with
# MEMBERS=true. Do not dispatch it before the held-out protocol's development gates are met.
# hints-timing times the catalogue's full build and one incremental update at the load target
# (scripts/measure-speech-hints-catalogue.py); it needs no engine and no audio.
set -euo pipefail

RUNS=${1:?"usage: ci-hints.sh RUNS_DIR"}
WORKTREE=${WORKTREE:-$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel)}
CASE_SET=${CASE_SET:?"set CASE_SET to hints-dev or hints-timing"}
ENGINE=${ENGINE:-}
ONLY=${ONLY:-}
ARMS=${ARMS:-}
MEMBERS=${MEMBERS:-false}
DISTRACTOR_SEEDS=${DISTRACTOR_SEEDS:-1}
THREADS=${THREADS:-4}
MODEL=${MODEL:-large-v3}
DECODE_MINUTES=${DECODE_MINUTES:-320}
ROOT=${ROOT:-/tmp/speech-hints}
PY=${PY:-"$WORKTREE/.venv/bin/python"}
SEED_DIR=${SEED_DIR:-"$ROOT/seed"}
export XDG_STATE_HOME=${XDG_STATE_HOME:-$RUNS/xdg-state}
BENCH="$WORKTREE/benchmarks/speech_languages"

log() { echo "[ci-hints $(date +%H:%M:%S)] $*"; }
die() { echo "[ci-hints] $*" >&2; exit 1; }

mkdir -p "$RUNS"
HEAD=$(git -C "$WORKTREE" rev-parse HEAD)
# The dispatch inputs reach Python through the environment, never pasted into its source.
write_suite() {
    CASE_SET="$CASE_SET" ENGINE="$ENGINE" ONLY="$ONLY" ARMS="$ARMS" THREADS="$THREADS" MODEL="$MODEL" HEAD="$HEAD" \
        MEMBERS="$MEMBERS" DISTRACTOR_SEEDS="$DISTRACTOR_SEEDS" \
        python3 - "$RUNS/suite.json" <<'EOF'
import json, os, sys
env = os.environ
json.dump({"case_set": env["CASE_SET"], "engine": env["ENGINE"] or None, "only": env["ONLY"] or None,
           "arms": env["ARMS"] or None,
           "threads": int(env["THREADS"]), "model": env["MODEL"], "head": env["HEAD"],
           "members": env["MEMBERS"] == "true" or env["CASE_SET"] == "hints-members",
           "distractor_seeds": int(env["DISTRACTOR_SEEDS"])}, open(sys.argv[1], "w"), indent=1)
EOF
}

case "$CASE_SET" in
    hints-timing)
        log "catalogue timing at the load target"
        "$PY" -I "$WORKTREE/scripts/measure-speech-hints-catalogue.py" --out "$RUNS/catalogue-timing.json"
        write_suite
        log "timing under $RUNS"
        exit 0 ;;
    hints-dev|hints-members|hints-heldout) ;;
    *) die "unknown CASE_SET $CASE_SET" ;;
esac

[ -n "$ENGINE" ] || die "set ENGINE for $CASE_SET"
read -r -a ONLY_IDS <<< "$ONLY"
read -r -a ARM_IDS <<< "$ARMS"
CASES="$ROOT/cases/$CASE_SET"
SHARD=$(echo -n "$ONLY" | sha256sum | cut -c1-8)
MEMBER_STAGE=false
if [ "$CASE_SET" = hints-members ] || [ "$MEMBERS" = true ]; then MEMBER_STAGE=true; fi

if [ ! -f "$CASES/manifest.json" ]; then
    log "build the $CASE_SET cases"
    if [ "$CASE_SET" = hints-heldout ]; then
        "$PY" -I "$BENCH/hints.py" build --set heldout --recipes "$BENCH/hints-heldout.json" \
            --heldout-protocol "$BENCH/protocol-hints-heldout.md" \
            --out "$CASES" --cache "$ROOT/cache" --fleurs-root "$ROOT/fleurs" ${ONLY_IDS[@]:+--only "${ONLY_IDS[@]}"}
    else
        "$PY" -I "$BENCH/hints.py" build --out "$CASES" --cache "$ROOT/cache" --fleurs-root "$ROOT/fleurs" ${ONLY_IDS[@]:+--only "${ONLY_IDS[@]}"}
    fi
fi

STAGE=()
if [ "$MEMBER_STAGE" = true ]; then
    STAGE=(--members)
else
    log "packing report for $ENGINE"
    "$PY" -I "$BENCH/hints.py" pack --cases "$CASES" --engine "$ENGINE" --model "$MODEL" --threads "$THREADS" \
        --out "$RUNS/pack-$ENGINE-$SHARD.json" ${ONLY_IDS[@]:+--only "${ONLY_IDS[@]}"}
    if [ -d "$SEED_DIR" ]; then STAGE=(--seed "$SEED_DIR"); fi
fi

# A shard that overruns still ships and scores what it decoded: the run file is appended per decode.
# Any other failure, such as a refusal for missing member decodes, scores what ran and then fails the job.
log "decode on $ENGINE (stops after $DECODE_MINUTES minutes)"
status=0
timeout "${DECODE_MINUTES}m" "$PY" -I "$BENCH/hints.py" run --cases "$CASES" --engine "$ENGINE" --model "$MODEL" \
    --threads "$THREADS" --distractor-seeds "$DISTRACTOR_SEEDS" \
    --out "$RUNS/hints-$ENGINE-$SHARD.jsonl" ${STAGE[@]:+"${STAGE[@]}"} ${ONLY_IDS[@]:+--only "${ONLY_IDS[@]}"} \
    ${ARM_IDS[@]:+--arms "${ARM_IDS[@]}"} || status=$?
[ "$status" -eq 0 ] || log "the decode ended early (status $status); the score below covers what ran"

[ -f "$RUNS/hints-$ENGINE-$SHARD.jsonl" ] || die "no run file was written"
# The members stage has no score: its cases would pool twice with the arms dispatch's score of the same cases.
if [ "$MEMBER_STAGE" = false ]; then
    "$PY" -I "$BENCH/hints.py" score --cases "$CASES" --runs "$RUNS/hints-$ENGINE-$SHARD.jsonl" \
        --out "$RUNS/score-$ENGINE-$SHARD.json" || log "the score step failed; the run file is the evidence"
fi
write_suite
log "runs and score under $RUNS"
# 124 is `timeout` stopping a long shard, which is evidence; any other status is a failure the job must show.
[ "$status" -eq 0 ] || [ "$status" -eq 124 ] || die "the decode failed with status $status"
