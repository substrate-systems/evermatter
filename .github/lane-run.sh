# The comparison of recalls, joined with the batch of 27 December: every test file of both that touches the read door, and the real engine.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true; fi
BAD=""
part() {  # part NAME SECONDS PYTEST-ARGS
  local name=$1 limit=$2 from=$SECONDS code; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1; code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  [ "$code" = 0 ] || BAD="$BAD [$name]"
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 6' | head -60
}
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
part "the door" 1500 -n 4 --dist loadfile -o timeout=180 tests/test_read_door*.py tests/test_release_agreement_store.py \
  tests/test_vocabulary_delta.py tests/test_find_referents_envelope.py tests/test_recall_reply_fits.py
part "titles, leads and records" 1500 -n 4 --dist loadfile -o timeout=180 tests/test_read_page_title_budget.py tests/test_subject_records.py \
  tests/test_title_links.py tests/test_source_closure.py tests/test_task_leads_newest_revision.py tests/test_context_task_context.py tests/test_recall_resolver_warm.py
part "the due list and its carriers" 1200 -n 4 --dist loadfile -o timeout=180 tests/test_due_list_release.py tests/test_due_state_carriers.py tests/test_connector_boundary.py
part "guards" 900 $(grep -vE '^(#|$)' tests/pr_guard_modules.txt | tr '\n' ' ')
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
part "review tests of the door with the engine" 1200 -p conftest native/test_review_H1.py native/test_recheck_H1.py
part "recalls through the door with the engine" 1500 -p conftest native/test_read_door_recall.py
part "search parity" 1200 -p conftest native/test_search_parity.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]
