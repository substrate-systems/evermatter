# The repository's guard modules, the tests that both sides of the merge changed, and every test file near the read door,
# in parts that each end inside their limit. Four workers, as the shards of the pull request have them.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|Finished" | head
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1

part() {  # part NAME SECONDS FILES: the counts, each red test with its reason, and the first lines of each reason
  local name=$1 limit=$2 from=$SECONDS; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short --durations=3 -n 4 --dist loadfile -o timeout=180 "$@" > /tmp/part.txt 2>&1
  echo "== $name ($# files): exit $? after $((SECONDS - from)) s"
  grep -E "\[ *[0-9]+%\]$" /tmp/part.txt | tail -1 | cut -c1-120
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-420
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-220 | awk '/^___/ {n = 0} n++ < 7' | head -90
}

mapfile -t guards < <(grep -oE "tests/test_[a-z0-9_A-Z]+\.py" tests/pr_guard_modules.txt | sort -u)
mapfile -t near < <(grep -lE "read_door|read_engine_recall_day|recall_fit|comparison_gaps|served_context|vocabulary_delta|find_referents" tests/test_*.py | sort)
mapfile -t release < <(grep -lE "captured_page_permits|release_among|describing_pages|stored_spelling|pages_beside|described_captures|due_list_filter|markdown_originals" tests/test_*.py | sort)
door=() ; rest=()
for file in "${near[@]}"; do case $file in *read_door*|*read_engine*|*recall*) door+=("$file");; *) rest+=("$file");; esac; done
third=$(( (${#rest[@]} + 2) / 3 ))
part "door and recall" 1500 "${door[@]}"
part "release of a captured file" 1200 "${release[@]}"
part "related 1" 1200 "${rest[@]:0:third}"
part "related 2" 1200 "${rest[@]:third:third}"
part "related 3" 1200 "${rest[@]:2*third}"
part "guard modules" 1200 "${guards[@]}"
