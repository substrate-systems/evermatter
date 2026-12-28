set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
echo "== 0. it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
tests() {  # NAME SECONDS ARGS: the counts, each red test by name, and what it said
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; echo "exit $?"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=+ .*(passed|failed|error)" "$T/$name.txt" | cut -c1-260
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-900 | head -150
}
echo "== 1. every test of the engine"
cargo test --locked --manifest-path $M 2>&1 | grep -E "^test result|FAILED|failed|panicked|error" | tail -20
echo "== 1b. the linter, with the version that the manifest names"
bash native/lint.sh > "$T/lint.txt" 2>&1; echo "lint exit $?"; grep -E -A8 "^(warning|error)" "$T/lint.txt" | cut -c1-240 | tail -60
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
E="$W/native/read-engine/target"
[ -x "$E/release/evermatter-read" ] && [ -x "$E/debug/evermatter-read" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$E/release/evermatter-read" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$E/debug/evermatter-read"
echo "== 2. the page and search comparisons with Python, as ci.yml runs them"
timeout 2400 "$PY" native/run_tests.py "pages and searches" > "$T/pages.txt" 2>&1; echo "exit $?"
grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) " "$T/pages.txt" | cut -c1-300
grep -E "^(E  |_____)" "$T/pages.txt" | cut -c1-900 | head -150
export PYTHONPATH="$W/src:$W/tests"
echo "== 3. the door in the real service"
tests service 2400 -p conftest native/test_read_door_service.py native/test_read_door_search.py
echo "== 4. the door"
tests door 1500 -n auto --dist loadfile tests/test_read_door_*.py tests/test_read_engine*.py
echo "== 5. stored links and the readers that show them"
tests links 2400 -n auto --dist loadfile tests/test_vault_store_relationships.py tests/test_vault_store_graph_readers.py tests/test_corpus_aware.py tests/test_get_links.py tests/test_inbound_index.py tests/test_pooled_store_mode.py tests/test_references_by_view.py tests/test_request_budget.py tests/test_unit_supersession.py tests/test_source_closure.py tests/test_source_closure_surfaces.py tests/test_source_corrections.py tests/test_source_correction_reads.py
echo "== 6. the guards of the repository"
tests guards 1800 -n auto --dist loadfile $(grep -v '^#' tests/pr_guard_modules.txt) tests/test_root_unique_names.py tests/test_tool_surface_contract.py tests/test_tool_surface_fingerprint.py tests/test_agent_tool_surface.py tests/test_package_skills.py tests/test_read_conformance.py
echo "== 7. the scoreboard"
PYTHONPATH="$W/src:$W/benchmarks" timeout 1800 "$PY" -m read_conformance --out "$T/board" --compare benchmarks/read_conformance/baseline.json 2>&1 | cut -c1-1500 | tail -70
echo "== 8. a planted mistake: a Source whose id two pages have counts as found, so its link shows. The test must be red."
P=src/evermatter/source_corrections.py
"$PY" - "$P" <<'PLANT'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
right = "    if len(paths) > 1:\n        raise SourceCorrectionUnchecked\n"
assert text.count(right) == 1
open(path, "w", encoding="utf-8").write(text.replace(right, ""))
PLANT
git diff --stat -- "$P"
tests planted 900 -p conftest native/test_read_units_parity.py -k replaced_source
git checkout -q -- "$P"
echo "== end"
