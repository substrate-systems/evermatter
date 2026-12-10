#!/usr/bin/env bash
# The protocol's CPU arms on a GitHub-hosted runner (heavy-media.yml, suite speech-cpu).
# Benches and evals run on GitHub Actions, not on local machines; this is the CPU half
# of protocol-heldout.md section 8 — driver-heldout.sh is the GPU half and dispatches
# to this job. Not for local use.
#
# Usage: ci-cpu.sh RUNS_DIR
#   RUNS_DIR receives every run JSONL, the score summaries, the decision output and
#   suite.json; the workflow uploads it as the speech-cpu-runs artifact.
#
# Environment (defaults in brackets):
#   WORKTREE   checkout under test                     [this script's repository]
#   CASE_SET   dev-smoke | dev-cpu | heldout | heldout-2 | heldout-3 | map | parakeet (required)
#   ONLY       space-separated case ids; restricts every arm in every built dir
#              (split a long case set over several dispatches; decide merges the
#              disjoint same-label files into one draw)
#   MAPS       map set only: the maps to run                [EW E]
#   SETTINGS   map set only: map-settings.json names        [every setting in the grid]
#   MAP_BASELINE  map set only: rerun | skip; rerun runs S0-cpu on the heldout-2 CPU
#              scope as built, the part 4 baseline of the CPU class   [skip]
#   MAP_SETS   map set only: the recipe sets to build and map; split them over
#              dispatches to stay under the job timeout
#              [dev mono-long heldout heldout-2 heldout-3 heldout-4]
#   MAP_FRESH  map set only: the set no development round used, scored alone into
#              map-summary-<set>.json when it is built                [heldout-4]
#   FORM       parakeet set only: heldout-2 | heldout-2-trim | dev (required)
#   BASELINES  parakeet set only: the stand-in arms that run after PK [A0 OracleIsolated]
#   BUDGET_MINUTES  parakeet set only: stop the arm that is running this many minutes
#              after the script starts, so its records are scored before the job
#              timeout                                   [no limit]
#   THREADS    fixed thread count for every CPU arm    [4]
#   ROOT       FLEURS download cache and the built cases [/tmp/speech-languages/fleurs]
#   STANDIN    the base-code copy (README "Stand-in arms") [$ROOT/standin]
#   PY         python with the media extra             [$WORKTREE/.venv/bin/python]
#   XDG_STATE_HOME                                     [$RUNS_DIR/xdg-state]
#
# One dispatch runs, in order and one job at a time in this one runner, for each case
# dir it builds: S0-cpu (arm A0 --force-sequential, stand-in) and P-cpu at the policy's
# cpu_batch_size (checkout under test). The protocol-1 case sets also run P-cpu-half at
# half of it, then O0 (stand-in) and O1 (checkout under test) on every case of the dir;
# protocols 2 and 3 (heldout-2, heldout-3) list neither. S0-cpu and the P-cpu arms read
# the amendments 14-15 scope of the dir (run.py's cpu_scope_ids; all cases when a dir
# has no scoped cases, which is the smoke set).
#
# Case sets:
#   dev-smoke   two short dev cases (dev-sustained-et-en, dev-mono-et): the wiring proof
#   dev-cpu     the development counterparts of amendments 14-15: dev-lowconf (4),
#               mono-long (6) and dev-noise-between (2)
#   heldout     recipes-heldout.json, for the section 8 driver's dispatch only;
#               O0 and O1 need every case, so a dispatch that cannot hold them splits
#               with ONLY
#   heldout-2   recipes-heldout-2.json, the second run's dispatch: S0-cpu and P-cpu on
#               the CPU scope; gate O does not run, so O0 and O1 are skipped
#   heldout-3   recipes-heldout-3.json, the third run's dispatch; protocol-heldout-3.md
#               keeps protocol 2's gates, so it runs and decides as heldout-2 does
#   map         the language map probe (README "Language map probe"): builds the dev,
#               mono-long, heldout and heldout-2 recipes as built and with --trim, runs
#               each map in MAPS over the scored subset (and, as built, over the
#               heldout-2 CPU scope, the part 4 timing cases), all SETTINGS in one
#               process per directory, then map-score writes map-summary.json
#   parakeet    the Parakeet probe (README "Parakeet probe"): builds FORM, where dev
#               is recipes-dev and recipes-mono-long with one-language cases only, and
#               runs PK on every build, then each of BASELINES sequentially (A0 as
#               S0-cpu, others as <arm>-cpu), on the cases inside parakeet-languages.json. It scores a build after each arm
#               on it, so a stopped arm still ships the scores of the arms before it
set -euo pipefail

RUNS=${1:?"usage: ci-cpu.sh RUNS_DIR"}
WORKTREE=${WORKTREE:-$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel)}
CASE_SET=${CASE_SET:?"set CASE_SET to dev-smoke, dev-cpu, heldout, heldout-2, heldout-3, map or parakeet"}
ONLY=${ONLY:-}
THREADS=${THREADS:-4}
ROOT=${ROOT:-/tmp/speech-languages/fleurs}
STANDIN=${STANDIN:-$ROOT/standin}
PY=${PY:-"$WORKTREE/.venv/bin/python"}
export XDG_STATE_HOME=${XDG_STATE_HOME:-$RUNS/xdg-state}
BENCH="$WORKTREE/benchmarks/speech_languages"

log() { echo "[ci-cpu $(date +%H:%M:%S)] $*"; }
die() { echo "[ci-cpu] $*" >&2; exit 1; }

# --- the stand-in copy (README "Stand-in arms"): harness at HEAD, product at base ----
HEAD=$(git -C "$WORKTREE" rev-parse HEAD)
BASE=$(git -C "$WORKTREE" merge-base HEAD origin/main)
log "harness ${HEAD:0:10}, base ${BASE:0:10}"
[ -f "$STANDIN/standin.json" ] || {
    mkdir -p "$STANDIN"
    git -C "$WORKTREE" archive HEAD benchmarks | tar -x -C "$STANDIN"
    git -C "$WORKTREE" archive "$BASE" src | tar -x -C "$STANDIN"
    printf '{"harness": "%s", "base": "%s"}\n' "$HEAD" "$BASE" > "$STANDIN/standin.json"
}
STANDIN_BENCH="$STANDIN/benchmarks/speech_languages"

# --- build the case set with the harness's own build step -----------------------------
BUILT_DIRS=()
build() { # recipes-file out-dir [only ids...]
    local recipes=$1 out=$2; shift 2
    BUILT_DIRS+=("$out")
    [ -f "$out/manifest.json" ] && { log "$out exists"; return; }
    "$PY" -I "$BENCH/run.py" build --recipes "$BENCH/$recipes" --root "$ROOT" --out "$out" ${@:+--only "$@"}
}
build_trim() { # recipes-file out-dir: the --trim build; its join check fails the build
    local recipes=$1 out=$2
    BUILT_DIRS+=("$out")
    [ -f "$out/manifest.json" ] && { log "$out exists"; return; }
    "$PY" -I "$BENCH/run.py" build --recipes "$BENCH/$recipes" --root "$ROOT" --out "$out" --trim
}
PROTOCOL=1
case "$CASE_SET" in
    dev-smoke)
        build recipes-dev.json "$ROOT/cases/dev-smoke" dev-sustained-et-en dev-mono-et ;;
    dev-cpu)
        build recipes-dev.json "$ROOT/cases/dev-lowconf" \
            dev-sustained-en-hi-x2 dev-sustained-hi-en-x2 dev-sustained-et-ka-x2 dev-sustained-en-ka-x2
        build recipes-mono-long.json "$ROOT/cases/mono-long"
        build recipes-dev.json "$ROOT/cases/dev-noise-between" \
            dev-noise-between-et-en dev-noise-between-ru-en ;;
    heldout)
        build recipes-heldout.json "$ROOT/cases/heldout" ;;
    heldout-2 | heldout-3)
        build "recipes-$CASE_SET.json" "$ROOT/cases/$CASE_SET"
        PROTOCOL=2 ;;  # run 3 changes no gate (protocol-heldout-3.md section 2)
    map)  # the recipe files the probe's scored subset and timing cases come from
        for name in ${MAP_SETS:-dev mono-long heldout heldout-2 heldout-3 heldout-4}; do
            build "recipes-$name.json" "$ROOT/cases/$name"
            build_trim "recipes-$name.json" "$ROOT/cases/$name-trim"
        done ;;
    parakeet)
        case "${FORM:?set FORM to heldout-2, heldout-2-trim or dev for the parakeet case set}" in
            heldout-2) build recipes-heldout-2.json "$ROOT/cases/heldout-2" ;;
            heldout-2-trim) build_trim recipes-heldout-2.json "$ROOT/cases/heldout-2-trim" ;;
            dev)
                build recipes-dev.json "$ROOT/cases/dev"
                build recipes-mono-long.json "$ROOT/cases/mono-long" ;;
            *) die "unknown FORM $FORM" ;;
        esac ;;
    *) die "unknown CASE_SET $CASE_SET" ;;
esac

# half of the policy's frozen cpu_batch_size (amendment 15, task 1.1c), from data not code
CPU_BATCH=$(python3 -c "import json; print(json.load(open('$WORKTREE/src/evermatter/media_models.json'))['speech']['faster_whisper']['batched']['cpu_batch_size'])")
HALF_BATCH=$(( CPU_BATCH / 2 ))
[ "$HALF_BATCH" -ge 1 ] || die "cpu_batch_size $CPU_BATCH has no half"

ids_in_dir() { # cases-dir -> all case ids, or the --only restriction of them
    ONLY="$ONLY" "$PY" -c "import os, sys; sys.path.insert(0, '$STANDIN_BENCH'); import run
cases, _ = run.load_cases(run.Path('$1'))
only = set(os.environ['ONLY'].split())  # a dispatch input: read here, never pasted into the source
print(' '.join(sorted(c.case_id for c in cases if not only or c.case_id in only)))"
}
scope_in_dir() { # cases-dir -> the amendments 14-15 scope ids (or all ids), restricted by ONLY
    ONLY="$ONLY" "$PY" -c "import os, sys; sys.path.insert(0, '$STANDIN_BENCH'); import run
cases, _ = run.load_cases(run.Path('$1'))
ids = run.cpu_scope_ids(cases, '$1') or [c.case_id for c in cases]
only = set(os.environ['ONLY'].split())  # a dispatch input: read here, never pasted into the source
print(' '.join(sorted(cid for cid in ids if not only or cid in only)))"
}
tag_of() { echo -n "$1" | sha256sum | cut -c1-8; }
map_ids_in_dir() { # cases-dir with-scope -> the scored ids (plus the CPU scope when with-scope is 1), by ONLY
    ONLY="$ONLY" "$PY" -c "import os, sys; sys.path.insert(0, '$BENCH'); import run
cases, _ = run.load_cases(run.Path('$1'))
ids = set(run.scored_ids(cases, run.load_json(run.MAP_PARTS)))
if '$2' == '1':
    ids |= set(run.cpu_scope_ids(cases, '$1'))
only = set(os.environ['ONLY'].split())  # a dispatch input: read here, never pasted into the source
print(' '.join(sorted(cid for cid in ids if not only or cid in only)))"
}

run_arm() { # bench arm label cases-dir ids extra...
    local bench=$1 arm=$2 label=$3 dir=$4 ids=$5; shift 5
    [ -n "$ids" ] || { log "$label on $(basename "$dir"): nothing in scope, skipping"; return; }
    local out
    out="$RUNS/$(basename "$dir")-$label-$(tag_of "$ids").jsonl"
    log "run $arm as $label on $(basename "$dir") [$ids]"
    "$PY" -I "$bench/run.py" run --arm "$arm" --label "$label" --cases "$dir" \
        --out "$out" --device cpu --threads "$THREADS" --only $ids "$@"
}

mkdir -p "$RUNS"
if [ "$CASE_SET" = parakeet ]; then
    BASELINES=${BASELINES:-"A0 OracleIsolated"}
    SELECT=(--within "$BENCH/parakeet-languages.json")
    [ "$FORM" = dev ] && SELECT+=(--one-language)  # the development cases enter only as one-language recordings
    # A Whisper baseline decodes with --force-sequential: the base code's CPU path, and the base policy has no CPU
    # batch size for the run header. A0 run that way is S0-cpu, its name in the other case sets.
    label_of() { case "$1" in PK) echo PK ;; A0) echo S0-cpu ;; *) echo "$1-cpu" ;; esac; }
    # Arms outer, builds inner: PK, the cheap arm, finishes on every build before a slow baseline starts.
    for arm in PK $BASELINES; do
        label=$(label_of "$arm")
        path=()
        [ "$arm" = PK ] || path=(--force-sequential)
        for dir in "${BUILT_DIRS[@]}"; do
            name=$(basename "$dir")
            ids=$(ids_in_dir "$dir")
            [ -n "$ids" ] || { log "$name: no case in ONLY, skipping"; continue; }
            limit=()
            if [ -n "${BUDGET_MINUTES:-}" ]; then
                left=$(( BUDGET_MINUTES * 60 - SECONDS ))  # SECONDS: bash counts them from the script start
                [ "$left" -gt 0 ] || { log "budget spent; $label on $name does not start"; continue; }
                # SIGINT stops run.py between cases or inside one; a record line is written whole or not at all
                limit=(timeout --signal=INT --kill-after=120 "$left")
            fi
            log "run $arm as $label on $name"
            # PK runs from the stand-in too: it decodes with no product code. A stopped arm keeps the records it wrote.
            "${limit[@]}" "$PY" -I "$STANDIN_BENCH/run.py" run --arm "$arm" --label "$label" --cases "$dir" \
                --out "$RUNS/$name-$label.jsonl" --device cpu --threads "$THREADS" --only $ids "${SELECT[@]}" \
                "${path[@]}" || log "$label on $name stopped or failed; scoring what it wrote"
            # Score every run file this build has so far; PK is paired with each baseline that has one.
            run_files=() pairs=()
            for scored in PK $BASELINES; do
                scored=$(label_of "$scored")
                [ -f "$RUNS/$name-$scored.jsonl" ] || continue
                run_files+=("$RUNS/$name-$scored.jsonl")
                [ "$scored" = PK ] || pairs+=("PK:$scored")
            done
            [ -f "$RUNS/$name-PK.jsonl" ] || pairs=()
            [ "${#run_files[@]}" -gt 0 ] || continue
            "$PY" -I "$BENCH/run.py" score --cases "$dir" --runs "${run_files[@]}" "${SELECT[@]}" \
                ${pairs[0]:+--pair "${pairs[@]}"} --out "$RUNS/$name-score.json" > "$RUNS/$name-score.md" 2>&1 \
                || log "score on $name failed; see $name-score.md"
        done
    done
    CASE_SET="$CASE_SET" FORM="$FORM" BASELINES="$BASELINES" ONLY="$ONLY" THREADS="$THREADS" \
        HEAD="$HEAD" BASE="$BASE" python3 - "$RUNS/suite.json" <<'EOF'
import json, os, sys
env = os.environ
json.dump({"case_set": env["CASE_SET"], "form": env["FORM"], "baselines": env["BASELINES"].split(),
           "only": env["ONLY"] or None, "threads": int(env["THREADS"]), "head": env["HEAD"], "base": env["BASE"]},
          open(sys.argv[1], "w"), indent=1)
EOF
    log "parakeet runs and scores under $RUNS"
    exit 0
fi
if [ "$CASE_SET" = map ]; then
    # The map runs from the checkout under test: the base code's policy has no batched.vad.
    MAPS=${MAPS:-"EW E"}
    SETTINGS=${SETTINGS:-$("$PY" -c "import json; print(' '.join(json.load(open('$BENCH/map-settings.json'))['settings']))")}
    MAP_BASELINE=${MAP_BASELINE:-skip}
    for kind in $MAPS; do
        for dir in "${BUILT_DIRS[@]}"; do
            name=$(basename "$dir")
            ids=$(map_ids_in_dir "$dir" "$([ "$name" = heldout-2 ] && echo 1 || echo 0)")
            [ -n "$ids" ] || { log "map $kind on $name: nothing in scope, skipping"; continue; }
            log "map $kind on $name [$ids]"
            # one process per directory: the settings share the readings, each charged as if alone
            "$PY" -I "$BENCH/run.py" map --map "$kind" --setting $SETTINGS --cases "$dir" --device cpu \
                --threads "$THREADS" --only $ids --out "$RUNS/map-$name-{map}-{setting}-{device}-$(tag_of "$ids").jsonl" \
                || log "map $kind on $name failed; the summary reports what ran"
        done
    done
    MAP_FILES=$(ls "$RUNS"/map-*.jsonl 2>/dev/null || true)
    [ -n "$MAP_FILES" ] || die "no map run files were written"
    map_score() { # [baseline files...]: map-summary.json over every map file
        "$PY" -I "$BENCH/run.py" map-score --cases "${BUILT_DIRS[@]}" --runs $MAP_FILES ${1:+--baseline "$@"} \
            --out "$RUNS/map-summary.json" > "$RUNS/map-summary.txt" 2>&1 || true
    }
    map_score  # scored before the baseline runs, so a timeout in S0-cpu still ships parts 1 to 3
    fresh=${MAP_FRESH:-heldout-4}
    FRESH_FILES=$(ls "$RUNS/map-$fresh"-*.jsonl 2>/dev/null | sort -u || true)  # the glob also takes $fresh-trim
    [ -z "$FRESH_FILES" ] || "$PY" -I "$BENCH/run.py" map-score --cases "$ROOT/cases/$fresh" "$ROOT/cases/$fresh-trim" \
        --runs $FRESH_FILES --out "$RUNS/map-summary-$fresh.json" > "$RUNS/map-summary-$fresh.txt" 2>&1 || true
    case "$MAP_BASELINE" in
        rerun)
            dir="$ROOT/cases/heldout-2"
            run_arm "$STANDIN_BENCH" A0 S0-cpu "$dir" "$(scope_in_dir "$dir")" --force-sequential
            mapfile -t baseline < <(ls "$RUNS"/heldout-2-S0-cpu-*.jsonl 2>/dev/null || true)
            [ "${#baseline[@]}" -gt 0 ] && map_score "${baseline[@]}" ;;
        skip) ;;
        *) die "MAP_BASELINE is rerun or skip, not $MAP_BASELINE" ;;
    esac
    CASE_SET="$CASE_SET" ONLY="$ONLY" THREADS="$THREADS" MAPS="$MAPS" SETTINGS="$SETTINGS" \
        MAP_BASELINE="$MAP_BASELINE" MAP_SETS="${MAP_SETS:-}" HEAD="$HEAD" BASE="$BASE" python3 - "$RUNS/suite.json" <<'EOF'
import json, os, sys
env = os.environ
json.dump({"case_set": env["CASE_SET"], "only": env["ONLY"] or None, "threads": int(env["THREADS"]),
           "maps": env["MAPS"].split(), "settings": env["SETTINGS"].split(), "map_baseline": env["MAP_BASELINE"],
           "map_sets": env["MAP_SETS"].split() or None,
           "head": env["HEAD"], "base": env["BASE"]}, open(sys.argv[1], "w"), indent=1)
EOF
    log "map runs and map-summary.json under $RUNS"
    exit 0
fi
for dir in "${BUILT_DIRS[@]}"; do
    scope=$(scope_in_dir "$dir")
    all=$(ids_in_dir "$dir")
    run_arm "$STANDIN_BENCH" A0 S0-cpu "$dir" "$scope" --force-sequential
    run_arm "$BENCH" P P-cpu "$dir" "$scope"
    if [ "$PROTOCOL" = 1 ]; then  # protocol 2 drops gate O (section 2 item 7) and lists no
        # P-cpu-half arm, so the heldout-2 and heldout-3 paths run exactly S0-cpu and P-cpu
        run_arm "$BENCH" P P-cpu-half "$dir" "$scope" --batch-size "$HALF_BATCH"
        run_arm "$STANDIN_BENCH" O0 O0 "$dir" "$all"
        run_arm "$BENCH" O1 O1 "$dir" "$all"
    fi
done

# --- score + decide over what ran; a partial CPU suite is evidence, not a failure -----
RUN_FILES=$(ls "$RUNS"/*.jsonl 2>/dev/null || true)
[ -n "$RUN_FILES" ] || die "no run files were written"
for dir in "${BUILT_DIRS[@]}"; do
    name=$(basename "$dir")
    files=$(ls "$RUNS/$name"-*.jsonl 2>/dev/null || true)
    [ -n "$files" ] || continue
    pairs=(--pair P-cpu:S0-cpu)
    [ "$PROTOCOL" = 1 ] && pairs+=(O1:O0)
    "$PY" -I "$BENCH/run.py" score --cases "$dir" --runs $files \
        --out "$RUNS/$name-score.json" "${pairs[@]}" || true
done
"$PY" -I "$BENCH/run.py" decide --protocol "$PROTOCOL" --runs $RUN_FILES --summary "$RUNS"/*-score.json \
    --expect-base "$BASE" --expect-product "$HEAD" --out "$RUNS/decision.json" \
    > "$RUNS/decision.md" 2>&1 || true
# The dispatch inputs reach Python through the environment, never pasted into its source.
CASE_SET="$CASE_SET" ONLY="$ONLY" THREADS="$THREADS" CPU_BATCH="$CPU_BATCH" HALF_BATCH="$HALF_BATCH" \
    HEAD="$HEAD" BASE="$BASE" python3 - "$RUNS/suite.json" <<'EOF'
import json, os, sys
env = os.environ
json.dump({"case_set": env["CASE_SET"], "only": env["ONLY"] or None, "threads": int(env["THREADS"]),
           "cpu_batch_size": int(env["CPU_BATCH"]), "half_batch_size": int(env["HALF_BATCH"]),
           "head": env["HEAD"], "base": env["BASE"]}, open(sys.argv[1], "w"), indent=1)
EOF
log "runs and decision under $RUNS"
