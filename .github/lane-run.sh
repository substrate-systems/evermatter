export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5900 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -200; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=900 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
lines rest <<'PARTS'
native/test_save_withdrawal.py -k owner_off
native/test_observation_twins.py
native/test_read_after_a_save.py native/test_saves_on_a_copy.py
native/test_hunt_S2.py
native/test_hunt_S2b.py
native/test_hunt_S3.py
native/test_evidence_file_saves.py native/test_source_file_saves.py
tests/test_delegation_envelope.py tests/test_delegation_envelope_gap_closure.py tests/test_delegation_envelope_surfaces.py tests/test_prominence.py tests/test_prominence_control.py tests/test_memory_settings.py tests/test_dreamer_cli.py tests/test_auto_quiet.py tests/test_state_move.py
native/test_approval_list_generated.py native/test_approval_list_parity.py native/test_cited_by_parity.py native/test_folded_names_parity.py
native/test_hunt_NC.py native/test_hunt_NE.py native/test_hunt_NR.py native/test_named_pages.py native/test_operand_proof.py native/test_page_links_parity.py
native/test_read_door_search.py native/test_read_engine.py native/test_read_engine_store_swap.py native/test_read_page_parity.py
native/test_recall_conversation_parity.py native/test_recall_day_parity.py native/test_recall_day_time.py native/test_recheck_L1.py
native/test_review_L1.py native/test_review_R1.py native/test_review_R2.py native/test_review_R3.py native/test_review_R4.py
native/test_review_advisory_family.py native/test_review_due_entry.py native/test_review_lists_generated.py native/test_review_state_faults.py
native/test_review_state_generated.py native/test_review_state_parity.py native/test_review_state_races.py native/test_review_state_writers.py
native/test_secret_forms.py native/test_shadowed_relation.py native/test_title_parity.py
PARTS
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: f2"
