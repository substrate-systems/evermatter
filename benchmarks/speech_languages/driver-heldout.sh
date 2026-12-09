#!/usr/bin/env bash
# Decision-run driver: protocol-heldout-2.md and protocol-heldout-3.md (which keeps the
# second protocol's rules), inheriting protocol-heldout.md section 8 and amendments 12-16
# except where the second protocol changes them.
#
# Usage: driver-heldout.sh RUN_DIR
#   RUN_DIR is a fresh folder the operator names; every run file, the score summary,
#   the decision JSON and the stand-in copy land under it.
#
# Environment (defaults in brackets):
#   WORKTREE   checkout under test                     [this script's repository]
#   CASES      the built held-out cases dir            (required)
#   RECIPES    the held-out recipes file               (required)
#   CPU_CASES  the speech-cpu case set to dispatch     [RECIPES's name: recipes-<set>.json]
#   FLEURS_ROOT the build's audio root                 (required)
#   PY         python with the speech extras           (required)
#   BASE       the base commit for the stand-in copy   [merge-base of WORKTREE HEAD vs origin/main]
#   THREADS    fixed thread count for the CPU arms     [4]
#   ADMIT_GIB  memory each heavy job asks for          [5]
#   UNIT       systemd unit name the driver runs under [driver-heldout-<RUN_DIR basename>]
#   XDG_STATE_HOME                                     [$RUN_DIR/xdg-state]
#
# Order (protocol 2 section 2 item 4): A0, A1, A1R, P, OracleRouting — one draw of every
# arm before any second draw — then P-r2, A1R-r2, A1-r2, A0-r2, and a third draw of any
# arm whose second draw differs. The chain arms (P-A1R, P-A1, A1RHS) and OracleIsolated
# do not run here; their checks carry over to the development set. The GPU half runs
# here; the CPU half — S0-cpu and P-cpu — runs on GitHub Actions, one dispatch of the
# speech-cpu job in .github/workflows/heavy-media.yml with cases=$CPU_CASES.
#   CPU_DISPATCH=run makes this script dispatch the job, wait for it and copy its
#   speech-cpu-runs artifact's JSONL files into $RUNS before scoring;
#   anything else (default) prints the dispatch and download commands instead, so the
#   operator can split the case set over dispatches with -f only="..." first.
# Base-code arms run from the stand-in copy (amendment 16); product arms from WORKTREE.
#
# Three fixes from the first run:
# - The driver re-launches itself under `systemd-run --user --unit=$UNIT --collect
#   --property=KillMode=process` unless it already runs in such a unit, so a terminal
#   or multiplexer restart cannot kill it.
# - An arm whose run file is incomplete restarts once with --resume, logged as an
#   infrastructure resume (section 10). A run file that already covers every case is
#   left alone.
# - Every function on the set -e path ends `return 0` (a missing one stopped the first
#   run's driver early).
#
# Each heavy job is admitted (`harness resources admit --allowance`) and, for a GPU job,
# nvidia-smi must show the card free first; a card found busy marks that arm gpu-busy.
# This script never runs on the held-out set until the operator points CASES at it.

set -euo pipefail

RUN_DIR=${1:?"usage: driver-heldout.sh RUN_DIR"}
WORKTREE=${WORKTREE:-$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel)}
CASES=${CASES:?"set CASES to the built held-out cases dir"}
RECIPES=${RECIPES:?"set RECIPES to the held-out recipes file"}
CPU_CASES=${CPU_CASES:-$(basename "$RECIPES" .json)}
CPU_CASES=${CPU_CASES#recipes-}
FLEURS_ROOT=${FLEURS_ROOT:?"set FLEURS_ROOT to the build's audio root"}
PY=${PY:?"set PY to a python with the speech extras"}
BASE=${BASE:-$(git -C "$WORKTREE" merge-base HEAD origin/main)}
THREADS=${THREADS:-4}
ADMIT_GIB=${ADMIT_GIB:-5}
RUNS="$RUN_DIR/runs"
STANDIN="$RUN_DIR/standin"
UNIT=${UNIT:-driver-heldout-$(basename "$RUN_DIR")}
export XDG_STATE_HOME=${XDG_STATE_HOME:-$RUN_DIR/xdg-state}

log() { echo "[driver $(date +%H:%M:%S)] $*"; }
die() { echo "[driver] $*" >&2; exit 1; }

# --- survive terminal restarts: run under a user systemd unit ---------------------------
# DRIVER_UNIT_OK is set inside the unit, so a second pass never re-launches.
if [ -z "${DRIVER_UNIT_OK:-}" ] && command -v systemd-run >/dev/null 2>&1 &&
   [ -d "/run/user/$(id -u)" ] && ! grep -q "$UNIT" /proc/self/cgroup 2>/dev/null; then
    env_args=(--setenv="PATH=$PATH" --setenv="DRIVER_UNIT_OK=1")
    for v in WORKTREE CASES RECIPES CPU_CASES FLEURS_ROOT PY BASE THREADS ADMIT_GIB XDG_STATE_HOME CPU_DISPATCH; do
        [ -n "${!v:-}" ] && env_args+=(--setenv="$v=${!v}")
    done
    log "re-launching under systemd unit $UNIT (a terminal restart cannot stop it)"
    exec systemd-run --user --unit="$UNIT" --collect --property=KillMode=process \
        --same-dir --wait --pipe "${env_args[@]}" "$(readlink -f "$0")" "$RUN_DIR"
fi

# --- stand-in copy of the base product code (README, 'Stand-in arms') -----------------
make_standin() {
    [ -d "$STANDIN/benchmarks/speech_languages" ] && { log "stand-in copy exists"; return 0; }
    log "stand-in copy: harness at $(git -C "$WORKTREE" rev-parse --short HEAD), base src at ${BASE:0:10}"
    mkdir -p "$STANDIN"
    git -C "$WORKTREE" archive HEAD benchmarks | tar -x -C "$STANDIN"
    mkdir -p "$STANDIN/src"
    git -C "$WORKTREE" archive "$BASE" src | tar -x -C "$STANDIN"
    printf '{"harness": "%s", "base": "%s"}\n' "$(git -C "$WORKTREE" rev-parse HEAD)" "$BASE" > "$STANDIN/standin.json"
    return 0
}

# --- guards -------------------------------------------------------------------------
admit() { # GiB
    until harness resources admit --allowance "$1"; do
        log "admission waits for $1 GiB"
        sleep 60
    done
    return 0
}

gpu_free() {
    # Any compute-apps row is another process on the card.
    [ -z "$(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | head -1)" ]
}

run_arm() { # repo arm label device extra...
    local repo=$1 arm=$2 label=$3 device=$4; shift 4
    local out="$RUNS/$label.jsonl"
    if [ -f "$out" ]; then
        local n
        n=$(grep -c '"case_id"' "$out" 2>/dev/null || true)
        n=${n:-0}
        if [ "$n" -ge "$CASE_TOTAL" ]; then
            log "$label: run file complete ($n/$CASE_TOTAL records), skipping"
            return 0
        fi
        [ -f "$out.resumed" ] && die "$label: still incomplete after its resume ($n/$CASE_TOTAL)"
        log "$label: run file incomplete ($n/$CASE_TOTAL); restarting with --resume (infrastructure resume, section 10)"
        touch "$out.resumed"
        set -- "$@" --resume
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
    return 0
}

draw_differs() { # label  -> 0 when draw 2 differs from draw 1
    PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" compare \
        "$RUNS/$1.jsonl" "$RUNS/$1-r2.jsonl" > "$RUNS/$1-compare.json" 2>/dev/null && return 1 || return 0
}

# --- build twice, compare manifests (protocol 2 section 4 item 5) -----------------------
[ -d "$CASES" ] || die "cases dir $CASES does not exist"
mkdir -p "$RUNS"
CASE_TOTAL=$(python3 -c "import json; print(len(json.load(open('$CASES/manifest.json'))['cases']))")
sha_first=$(sha256sum "$CASES/manifest.json" | cut -d' ' -f1)
log "manifest sha256 $sha_first over $CASE_TOTAL cases (a second build of the same recipes must reproduce it)"
if ! PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" build \
    --recipes "$RECIPES" \
    --root "$FLEURS_ROOT" --out "$RUN_DIR/build-check"; then
    die "second build failed; the manifests-match check needs two builds"
fi
[ -f "$RUN_DIR/build-check/manifest.json" ] || die "second build wrote no manifest.json"
sha_second=$(sha256sum "$RUN_DIR/build-check/manifest.json" | cut -d' ' -f1)
[ "$sha_first" = "$sha_second" ] || die "the two builds' manifests differ: $sha_first vs $sha_second"
log "second build reproduces the manifest"
python3 - "$RUN_DIR/driver.json" <<EOF
import json, sys, subprocess
json.dump({
    "manifest_sha256": "$sha_first",
    "repo_head": subprocess.run(["git", "-C", "$WORKTREE", "rev-parse", "HEAD"],
                                capture_output=True, text=True).stdout.strip(),
    "base_commit": "$BASE", "threads": $THREADS, "cases_dir": "$CASES",
    "systemd_unit": "$UNIT",
}, open(sys.argv[1], "w"), indent=2)
EOF

make_standin

# --- GPU decodes, protocol 2 order: every arm's first draw, then the -r2 draws ---------
# The order lives here once; the product arm (P) runs from the checkout under test,
# every other arm from the stand-in copy of the base code.
for label in A0 A1 A1R P OracleRouting; do
    case $label in P) repo=$WORKTREE ;; *) repo=$STANDIN ;; esac
    run_arm "$repo" "$label" "$label" cuda
done

# --- second draws, reverse order -------------------------------------------------------
for label in P A1R A1 A0; do
    case $label in P) repo=$WORKTREE ;; *) repo=$STANDIN ;; esac
    run_arm "$repo" "$label" "$label-r2" cuda
done
for label in A0 A1 A1R P; do
    [ -f "$RUNS/$label.jsonl" ] && [ -f "$RUNS/$label-r2.jsonl" ] || continue
    if draw_differs "$label"; then
        log "$label: draw 2 differs; third draw (section 8 step 4)"
        case $label in P) repo=$WORKTREE ;; *) repo=$STANDIN ;; esac
        run_arm "$repo" "$label" "$label-r3" cuda
    fi
done

# --- CPU arms (protocol 2 section 2 item 8): dispatched to GitHub Actions --------------
# S0-cpu and P-cpu run in heavy-media.yml's speech-cpu job on the runner's CPU, one job
# at a time, at a fixed thread count, on this run's monolingual_long, switch_lowconf
# and noise-between cases. Gate O does not run, so O0 and O1 are not dispatched.
# ci-cpu.sh builds CASE_SET there; CPU_CASES (heldout-2 or heldout-3) is this driver's dispatch.
BRANCH=$(git -C "$WORKTREE" branch --show-current)
if [ "${CPU_DISPATCH:-print}" = "run" ]; then
    gh workflow run heavy-media.yml --ref "$BRANCH" \
        -f suite=speech-cpu -f cases="$CPU_CASES" -f threads="$THREADS"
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
    log "  gh workflow run heavy-media.yml --ref $BRANCH -f suite=speech-cpu -f cases=$CPU_CASES -f threads=$THREADS"
    log "then download its artifact before score/decide:"
    log "  gh run download <run-id> -n speech-cpu-runs -D $RUN_DIR/ci && cp $RUN_DIR/ci/*.jsonl $RUNS/"
    log "split a too-long set over dispatches with -f only=\"<case ids>\"; decide merges the shards"
fi

# --- score + decide (section 5 step 4) -------------------------------------------------
admit 2
RUN_FILES=$(ls "$RUNS"/*.jsonl 2>/dev/null || true)
[ -n "$RUN_FILES" ] || die "no run files were written"
PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" score \
    --cases "$CASES" --runs $RUN_FILES --out "$RUN_DIR/score.json" \
    --pair P:A0 A1:A0 A1R:A0 P:OracleRouting A1:OracleRouting A1R:OracleRouting P-cpu:S0-cpu
PYTHONPATH="$WORKTREE/src" "$PY" "$WORKTREE/benchmarks/speech_languages/run.py" decide \
    --protocol 2 --runs $RUN_FILES --summary "$RUN_DIR/score.json" \
    --expect-base "$BASE" --expect-product "$(git -C "$WORKTREE" rev-parse HEAD)" \
    --out "$RUN_DIR/decision.json"
log "decision written to $RUN_DIR/decision.json"
