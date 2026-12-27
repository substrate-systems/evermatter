# The tests of the read door that this change touches, and the strict gate of the specification.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
BAD=""

part() {  # part EXPECTED NAME SECONDS PYTEST-ARGS: the counts, and each red test with the first lines of its reason
  local expected=$1 name=$2 limit=$3 from=$SECONDS code; shift 3
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1
  code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  [ "$code" = "$expected" ] || { echo "NOT AS EXPECTED: $name wanted $expected"; BAD="$BAD [$name]"; }
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-300 | awk '/^___/ {n = 0} n++ < 7' | head -120
}

"$W/.venv/bin/python" -m ruff --version 2>/dev/null || uvx ruff --version
uvx ruff check --output-format concise $(git diff --name-only HEAD~6 -- src tests | grep '\.py$') | tail -25
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
part 0 "the changed files" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_recall.py tests/test_read_door_judge_parts.py \
  tests/test_read_door_shadow.py tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_read_door_release_store.py \
  tests/test_recall_summary.py
part 0 "the door's other files" 900 -n 4 --dist loadfile -o timeout=180 tests/test_vocabulary_delta.py \
  tests/test_read_door_on.py tests/test_recall_reply_fits.py tests/test_activate_context_request_path.py tests/test_request_budget.py
part 0 "titles, leads and methods" 900 -n 4 --dist loadfile -o timeout=180 tests/test_title_links.py tests/test_source_closure.py \
  tests/test_task_leads_newest_revision.py tests/test_context_task_context.py tests/test_recall_resolver_warm.py tests/test_subject_records.py \
  tests/test_read_page_title_budget.py tests/test_working_set_resolve.py
part 0 "guards that read the repository" 600 tests/test_scaffold_no_leak.py tests/test_ci_reliability_contract.py tests/test_vault_store_table_registry.py
echo "== openspec"
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- > /tmp/gate.txt 2>&1
gate=$?
tail -5 /tmp/gate.txt; echo "openspec gate $gate"
[ "$gate" = 0 ] || BAD="$BAD [openspec]"
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]
