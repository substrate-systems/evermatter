export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5900 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in history) within python -m write_conformance --history $2 --steps 200 --candidate served --layout $3 --out $T/history-$2-$3;; tests/*) own "$@";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
lines asked <<'PARTS'
native/test_save_withdrawal.py -k one_save_of_each
tests/test_save_audit_asked.py tests/test_save_audit_expiry.py tests/test_save_route.py tests/test_save_route_opening.py
native/test_served_saves.py -k 'add_observation and root'
native/test_served_saves.py -k 'add_observation and nested'
native/test_served_saves.py -k 'create_note and root'
native/test_served_saves.py -k 'create_note and nested'
native/test_served_saves.py -k 'edit_note and root'
native/test_served_saves.py -k 'edit_note and nested'
native/test_served_saves.py -k 'supersede_note and root'
native/test_served_saves.py -k 'supersede_note and nested'
native/test_served_saves.py -k 'save_episode and root'
native/test_served_saves.py -k 'save_episode and nested'
native/test_served_saves.py -k 'add_record and root'
native/test_served_saves.py -k 'add_record and nested'
native/test_served_saves.py -k 'edit_record and root'
native/test_served_saves.py -k 'edit_record and nested'
native/test_served_saves.py -k 'add_plan_item and root'
native/test_served_saves.py -k 'add_plan_item and nested'
native/test_served_saves.py -k 'edit_plan_item and root'
native/test_served_saves.py -k 'edit_plan_item and nested'
native/test_served_saves.py -k 'change_records and root'
native/test_served_saves.py -k 'change_records and nested'
native/test_served_saves.py -k 'manage_memory_file and root'
native/test_served_saves.py -k 'manage_memory_file and nested'
native/test_save_histories.py
tests/test_write_conformance.py
tests/test_save_audit.py
tests/test_save_audit_kept.py tests/test_save_audit_scopes.py
history 2 root
history 2 nested
history 3 root
history 3 nested
native/test_save_route.py
native/test_save_sensitivity.py
tests/test_save_histories.py tests/test_save_rebuild.py tests/test_save_state.py tests/test_queued_core_save.py
tests/test_agent_text_plain.py tests/test_bounded_graph_join.py tests/test_cell_id_format_in_step.py tests/test_ci_reliability_contract.py tests/test_ci_reruns.py tests/test_connector_guardrails.py tests/test_corpus_context_flight_join.py tests/test_epistemic_projector.py tests/test_lazy_imports.py tests/test_mcp_schema_fidelity.py tests/test_media_openers.py tests/test_membench_tool_selection_canonical.py tests/test_membench_utility_cell_fixture.py tests/test_page_deciders.py tests/test_preferred_command_names.py tests/test_read_engine_literals.py tests/test_release_exits.py tests/test_remote_owner_invariants.py tests/test_repository_docs_reads.py tests/test_scaffold_no_leak.py tests/test_setting_names_in_step.py tests/test_subprocess_text_encoding.py tests/test_timing_assertion_hygiene.py tests/test_tool_schema_budget.py tests/test_uv_lock_policy.py tests/test_vault_store_search_requests.py tests/test_vault_store_sidecar_registry.py tests/test_vault_store_table_registry.py
PARTS
python - "$T" <<'PY'
import json, sys
from pathlib import Path
from collections import Counter, defaultdict
total, planted, reports = defaultdict(lambda: defaultdict(Counter)), defaultdict(lambda: defaultdict(Counter)), 0
def add(where, command, figures):
    into = total[command]
    into["sums"].update(checked=figures["checked"], different=figures["different"])
    for kind in ("classes", "unchecked", "unjudged"): into[kind].update(figures[kind])
def plant(where, faults):
    for command, each in faults.items():
        for fault, count in each.items():
            planted[command][fault].update(planted=count["planted"], found=count["found"])
            if count["missed"]: print("NOT FOUND", where, command, fault, count["missed"])
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    board = json.loads(path.read_text())
    if not board.get("audits"): continue
    where = str(path.relative_to(sys.argv[1]))
    print("REPORT", where, "steps/matched/diff/broken", board["steps"], board["matched"], board["different"], len(board["broken"]))
    for name, audit in board["audits"].items():
        reports += 1
        if audit["state"] != "checked_pages_equal": print("AUDIT", where, name, audit["state"], audit["saves"], audit["saves_unread"])
        for command, checks in audit["commands"].items(): add(where, command, checks["asked"])
        for example in audit["examples"]: print("EXAMPLE", name, json.dumps(example))
        plant(f"{where} {name}", audit["planted"])
for path in sorted(Path(sys.argv[1]).rglob("histories.json")):
    for one in json.loads(path.read_text()):
        reports += 1
        print("HISTORY", one["seed"], one["layout"], one["saves"], one["by_the_core"], str(one["red"])[:1500], str(one["first"])[:600])
        for command, figures in one["asked"].items(): add(path.name, command, figures)
        plant(f"history {one['seed']} {one['layout']}", one["planted"])
print("AUDITS READ", reports)
for command, kinds in sorted(total.items()): print("ASKED", command, {kind: dict(count) for kind, count in kinds.items()})
for command, faults in sorted(planted.items()): print("PLANTED", command, {fault: f"{count['found']}/{count['planted']}" for fault, count in faults.items()})
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: asked"
