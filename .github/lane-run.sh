# The engine, the door and the page reads after a merge, with the small checks of the pull request. Every red test is named.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi

part() {  # part NAME SECONDS PYTEST-ARGS: the counts, each red test with its reason, and the first lines of each reason
  local name=$1 limit=$2 from=$SECONDS; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short --durations=4 "$@" > /tmp/part.txt 2>&1
  echo "== $name: exit $? after $((SECONDS - from)) s"
  grep -E "\[ *[0-9]+%\]$" /tmp/part.txt | tail -1 | cut -c1-120
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in |^[0-9.]+s (call|setup)" /tmp/part.txt | cut -c1-500
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 8' | head -120
}

echo "== small checks"
. infra/tool-versions.env
uvx --from "ruff==$RUFF_VERSION" ruff check . --select F 2>&1 | tail -8
uv run --frozen python scripts/generate-capabilities.py --check 2>&1 | tail -3; echo "capabilities ${PIPESTATUS[0]}"
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- 2>&1 | tail -6; echo "openspec gate ${PIPESTATUS[0]}"

echo "== engine build and its own tests"
E=native/read-engine
cargo build --release --locked --manifest-path $E/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
cargo test --locked --manifest-path $E/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|test result: |FAILED|panicked" | head -40
cargo build --locked --manifest-path $E/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -10
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
export PYTHONPATH="$W/src:$W/tests"

# These end a read at a chosen look at the clock, which only a debug build has. The page reads run on it as a whole.
timed=(native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole
       native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them)
export EVERMATTER_READ_ENGINE_BINARY="$W/$E/target/debug/evermatter-read"
part "timed, debug engine" 600 -p conftest "${timed[@]}"
part "page reads, debug engine" 1500 -p conftest "${timed[@]/#/--deselect=}" native/test_page_roles_parity.py native/test_read_page_parity.py native/test_page_links_parity.py

export EVERMATTER_READ_ENGINE_BINARY="$W/$E/target/release/evermatter-read"
part "parity" 1500 -p conftest native/test_search_parity.py native/test_recall_parity.py
part "door, search and recall" 1500 -p conftest native/test_read_door_search.py native/test_read_door_recall.py
part "door, service and lag" 1200 -p conftest native/test_read_door_service.py native/test_recall_behind.py
part "other recalls" 900 -p conftest native/test_recall_day_parity.py native/test_recall_work_parity.py native/test_recall_units_parity.py native/test_recall_conversation_parity.py
part "review tests of the door" 1200 -p conftest native/test_review_H1.py native/test_recheck_H1.py native/test_review_B1.py
