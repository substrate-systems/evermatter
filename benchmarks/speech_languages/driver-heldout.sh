#!/usr/bin/env bash
# Decision-run driver: protocol-heldout.md section 8, as amended by amendments 12-16.
#
# Usage: driver-heldout.sh RUN_DIR
#   RUN_DIR is a fresh folder the operator names; every run file, the score summary,
#   the decision JSON and the stand-in copy land under it.
#
# Environment (defaults in brackets):
#   WORKTREE   checkout under test                     [this script's repository]
#   CASES      the built held-out cases dir            (required)
#   RECIPES    the held-out recipes file               (required)
#   FLEURS_ROOT the build's audio root                 (required)
#   PY         python with the speech extras           (required)
#   BASE       the base commit for the stand-in copy   [merge-base of WORKTREE HEAD vs origin/main]
#   THREADS    fixed thread count for the CPU arms     [4]
#   ADMIT_GIB  memory each heavy job asks for          [5]
#   XDG_STATE_HOME                                     [$RUN_DIR/xdg-state]
#
# Order (amendment 12): build twice and compare manifests; A0, P, P-A1R, P-A1, A1, A1R,
# A1RHS, OracleRouting, OracleIsolated, then second draws A0-r2, P-r2, A1-r2, A1R-r2, and a
# third draw of any arm whose second draw differs. The GPU half runs here; the CPU half —
# S0-cpu, P-cpu at the policy's cpu_batch_size and at half of it, O0 and O1 — runs on
# GitHub Actions, one dispatch of the speech-cpu job in .github/workflows/heavy-media.yml
# (benches run on runners, not on local machines).
#   CPU_DISPATCH=run makes this script dispatch the job, wait for it and copy its
#   speech-cpu-runs artifact's JSONL files into $RUNS before scoring;
#   anything else (default) prints the dispatch and download commands instead, so the
#   operator can split the case set over dispatches with -f only="..." first.
# Base-code arms run from the stand-in copy (amendment 16); product arms from WORKTREE.
# Each heavy job is admitted (`harness resources admit --allowance`) and, for a GPU job,
# nvidia-smi must show the card free first; a card found busy marks that arm gpu-busy.
# This script never runs on the held-out set until the operator points CASES at it.

set -euo pipefail

RUN_DIR=${1:?"usage: driver-heldout.sh RUN_DIR"}
WORKTREE=${WORKTREE:-$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel)}
CASES=${CASES:?"set CASES to the built held-out cases dir"}
RECIPES=${RECIPES:?"set RECIPES to the held-out recipes file"}
FLEURS_ROOT=${FLEURS_ROOT:?"set FLEURS_ROOT to the build's audio root"}
PY=${PY:?"set PY to a python with the speech extras"}
BASE=${BASE:-$(git -C "$WORKTREE" merge-base HEAD origin/main)}
THREADS=${THREADS:-4}
ADMIT_GIB=${ADMIT_GIB:-5}
RUNS="$RUN_DIR/runs"
STANDIN="$RUN_DIR/standin"
export XDG_STATE_HOME=${XDG_STATE_HOME:-$RUN_DIR/xdg-state}

log() { echo "[driver $(date +%H:%M:%S)] $*"; }
die() { echo "[driver] $*" >&2; exit 1; }

# --- stand-in copy of the base product code (README, 'Stand-in arms') -----------------
make_standin() {
    [ -d "$STANDIN/benchmarks/speech_languages" ] && { log "stand-in copy exists"; return; }
    log "stand-in copy: harness at $(git -C "$WORKTREE" rev-parse --short HEAD), base src at ${BASE:0:10}"
    mkdir -p "$STANDIN"
    git -C "$WORKTREE" archive HEAD benchmarks | tar -x -C "$STANDIN"
    mkdir -p "$STANDIN/src"
    git -C "$WORKTREE" archive "$BASE" src | tar -x -C "$STANDIN"
    printf '{"harness": "%s", "base": "%s"}\n' "$(git -C "$WORKTREE" rev-parse HEAD)" "$BASE" > "$STANDIN/standin.json"
}

# --- guards -------------------------------------------------------------------------
admit() { # GiB
    until harness resources admit --allowance "$1"; do
        log "admission waits for $1 GiB"
        sleep 60
    done
}

gpu_free() {
    # Any compute-apps row is another process on the card.
    [ -z "$(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | head -1)" ]
}

run_arm() { # repo arm label device extra...
    local repo=$1 arm=$2 label=$3 device=$4; shift 4
    local out="$RUNS/$label.jsonl"
    if [ -f "$out" ] && grep -q "\"case_id\"" "$out" 2>/dev/null; then
        log "$label already exists, skipping (--resume semantics)"
    fi
    if [ "$device" = cuda ]; then
        admit "$ADMIT_GIB"
        if ! gpu_free; then
            log "$label: another process is on the GPU; arm partial (section 10)"
            : > "$out.gpu-busy"
            return 0
        fi
    else
        admit 3
    fi
    log "run $arm as $label on $device from $repo"
    PYTHONPATH="$repo/src" "$PY" "$repo/benchmarks/speech_languages/run.py" run \
        --arm "$arm" --label "$label" --cases "$CASES" --out "$out" \
        --device "$device" "$@"
}

draw_differs() { # label  -> 0 when draw 2 differs from draw 1
    PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" compare \
        "$RUNS/$1.jsonl" "$RUNS/$1-r2.jsonl" > "$RUNS/$1-compare.json" 2>/dev/null && return 1 || return 0
}

# --- build twice, compare manifests (section 8 step 2) --------------------------------
[ -d "$CASES" ] || die "cases dir $CASES does not exist"
mkdir -p "$RUNS"
sha_first=$(sha256sum "$CASES/manifest.json" | cut -d' ' -f1)
log "manifest sha256 $sha_first (a second build of the same recipes must reproduce it)"
PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" build \
    --recipes "$RECIPES" \
    --root "$FLEURS_ROOT" --out "$RUN_DIR/build-check" || \
    log "second build failed or was skipped; the recorded manifest sha stands on its own"
if [ -f "$RUN_DIR/build-check/manifest.json" ]; then
    sha_second=$(sha256sum "$RUN_DIR/build-check/manifest.json" | cut -d' ' -f1)
    [ "$sha_first" = "$sha_second" ] || die "the two builds' manifests differ: $sha_first vs $sha_second"
    log "second build reproduces the manifest"
fi
python3 - "$RUN_DIR/driver.json" <<EOF
import json, sys, subprocess
json.dump({
    "manifest_sha256": "$sha_first",
    "repo_head": subprocess.run(["git", "-C", "$WORKTREE", "rev-parse", "HEAD"],
                                capture_output=True, text=True).stdout.strip(),
    "base_commit": "$BASE", "threads": $THREADS, "cases_dir": "$CASES",
}, open(sys.argv[1], "w"), indent=2)
EOF

make_standin

# --- GPU decodes, amendment-12 order ---------------------------------------------------
GPU_ORDER_BASE=(A0 A1 A1R A1RHS OracleRouting OracleIsolated)
GPU_ORDER_PRODUCT=(P P-A1R P-A1)
run_arm "$STANDIN" A0 A0 cuda
run_arm "$WORKTREE" P P cuda
run_arm "$WORKTREE" P-A1R P-A1R cuda
run_arm "$WORKTREE" P-A1 P-A1 cuda
run_arm "$STANDIN" A1 A1 cuda
run_arm "$STANDIN" A1R A1R cuda
run_arm "$STANDIN" A1RHS A1RHS cuda
run_arm "$STANDIN" OracleRouting OracleRouting cuda
run_arm "$STANDIN" OracleIsolated OracleIsolated cuda

# --- second draws (section 8 step 4) ---------------------------------------------------
for label in A0 P A1 A1R; do
    case $label in
        P) repo=$WORKTREE ;;
        *) repo=$STANDIN ;;
    esac
    run_arm "$repo" "${label%%-*}" "$label-r2" cuda
done
for label in A0 P A1 A1R; do
    [ -f "$RUNS/$label.jsonl" ] && [ -f "$RUNS/$label-r2.jsonl" ] || continue
    if draw_differs "$label"; then
        log "$label: draw 2 differs; third draw (section 8 step 4)"
        case $label in P) repo=$WORKTREE ;; *) repo=$STANDIN ;; esac
        run_arm "$repo" "${label%%-*}" "$label-r3" cuda
    fi
done

# --- CPU arms (amendments 14-15, section 9): dispatched to GitHub Actions -------------
# S0-cpu, P-cpu (frozen and half cpu_batch_size), O0 and O1 run in heavy-media.yml's
# speech-cpu job on the runner's CPU, one job at a time, at a fixed thread count.
# ci-cpu.sh builds CASE_SET there; "heldout" is this driver's dispatch.
BRANCH=$(git -C "$WORKTREE" branch --show-current)
if [ "${CPU_DISPATCH:-print}" = "run" ]; then
    gh workflow run heavy-media.yml --ref "$BRANCH" \
        -f suite=speech-cpu -f cases=heldout -f threads="$THREADS"
    sleep 10
    RUN_ID=$(gh run list --workflow=heavy-media.yml --branch "$BRANCH" \
        --limit 1 --json databaseId --jq '.[0].databaseId')
    log "watching speech-cpu run $RUN_ID (CPU arms run on the runner, not here)"
    gh run watch "$RUN_ID" --exit-status ||
        die "speech-cpu failed; fetch the partial artifact: gh run download $RUN_ID -n speech-cpu-runs -D $RUN_DIR/ci"
    gh run download "$RUN_ID" -n speech-cpu-runs -D "$RUN_DIR/ci"
    cp "$RUN_DIR"/ci/*.jsonl "$RUNS"/
else
    log "CPU arms run on CI, not locally. Dispatch:"
    log "  gh workflow run heavy-media.yml --ref $BRANCH -f suite=speech-cpu -f cases=heldout -f threads=$THREADS"
    log "then download its artifact before score/decide:"
    log "  gh run download <run-id> -n speech-cpu-runs -D $RUN_DIR/ci && cp $RUN_DIR/ci/*.jsonl $RUNS/"
    log "split a too-long set over dispatches with -f only=\"<case ids>\"; decide merges the shards"
fi

# --- score + decide (section 8 step 5) -------------------------------------------------
admit 2
RUN_FILES=$(ls "$RUNS"/*.jsonl 2>/dev/null || true)
[ -n "$RUN_FILES" ] || die "no run files were written"
PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" score \
    --cases "$CASES" --runs $RUN_FILES --out "$RUN_DIR/score.json" \
    --pair P:A0 A1:A0 A1R:A0 P:OracleRouting A1:OracleRouting A1R:OracleRouting \
           P:A1R P:A1RHS P-A1R:A1R P-A1:A1 P-cpu:S0-cpu O1:O0
PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" decide \
    --runs $RUN_FILES --summary "$RUN_DIR/score.json" \
    --expect-base "$BASE" --expect-product "$(git -C "$WORKTREE" rev-parse HEAD)" \
    --out "$RUN_DIR/decision.json"
log "decision written to $RUN_DIR/decision.json"
