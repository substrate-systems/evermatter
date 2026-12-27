# The tests of the read door's judge, the same tests without its last repairs, one probe, and the real engine.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
BAD=""

part() {  # part EXPECTED NAME SECONDS PYTEST-ARGS: the exit code, the counts and the red tests go to the digest, which ends the log
  local expected=$1 name=$2 limit=$3 code; shift 3
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1
  code=$?
  {
    echo "== $name: exit $code, $(grep -oE "[0-9]+ (passed|failed|skipped|errors?)" /tmp/part.txt | tail -4 | tr '\n' ' ')"
    # Red has to mean failed tests: 1 is that, and nothing else is.
    if [ "$code" != "$expected" ]; then
      echo "NOT AS EXPECTED: $name wanted $expected"
      grep -E "^(FAILED|ERROR) " /tmp/part.txt | cut -c1-200 | head -8
      grep -E "^E  " /tmp/part.txt | cut -c1-240 | head -12
    elif [ "$expected" = 1 ]; then
      grep -E "^FAILED " /tmp/part.txt | sed -E 's/^FAILED [^:]*::([a-z0-9_]+).*/\1/' | sort | uniq -c | cut -c1-150 | head -7
    fi
  } >> /tmp/digest.txt
  [ "$code" = "$expected" ] || BAD="$BAD [$name]"
}
: > /tmp/digest.txt

echo "== openspec"
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- > /tmp/gate.txt 2>&1
gate=$?
echo "openspec gate $gate: $(tail -1 /tmp/gate.txt)" >> /tmp/digest.txt
[ "$gate" = 0 ] || BAD="$BAD [openspec]"

. infra/tool-versions.env
{
echo "== ruff: must find nothing in F, and what it says of the changed files"
uvx --from "ruff==$RUFF_VERSION" ruff check . --select F --exclude 'tests/test_review_probe_*.py' --output-format concise | tail -3
[ "${PIPESTATUS[0]}" = 0 ] || BAD="$BAD [ruff F]"
uvx --from "ruff==$RUFF_VERSION" ruff check --output-format concise src/evermatter/commands.py src/evermatter/context_task.py src/evermatter/find.py src/evermatter/read_door.py src/evermatter/read_door_ingress.py src/evermatter/read_door_process.py src/evermatter/read_door_release.py src/evermatter/read_door_serve.py src/evermatter/read_door_shadow.py src/evermatter/recall_summary.py src/evermatter/subject_records.py src/evermatter/working_set.py tests/test_context_task_context.py tests/test_read_door_judge_parts.py tests/test_read_door_recall.py tests/test_read_door_release_store.py tests/test_read_door_search.py tests/test_read_door_serve.py tests/test_read_door_shadow.py tests/test_source_closure.py tests/test_subject_records.py tests/test_task_leads_newest_revision.py tests/test_title_links.py | tail -6 | cut -c1-200
} >> /tmp/digest.txt 2>&1
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
JUDGE="tests/test_read_door_recall.py tests/test_read_door_judge_parts.py tests/test_read_door_shadow.py tests/test_read_door_search.py"
SERVE="tests/test_read_door_serve.py tests/test_title_links.py"
STORE="tests/test_read_door_release_store.py"
part 0 "the changed files" 900 -n 4 --dist loadfile -o timeout=180 $JUDGE $SERVE $STORE tests/test_recall_summary.py
part 0 "the door's other files" 900 -n 4 --dist loadfile -o timeout=180 tests/test_vocabulary_delta.py tests/test_read_door_on.py \
  tests/test_recall_reply_fits.py tests/test_activate_context_request_path.py tests/test_request_budget.py tests/test_find_referents_envelope.py \
  tests/test_find_budget.py
part 0 "titles, leads and methods" 900 -n 4 --dist loadfile -o timeout=180 tests/test_source_closure.py \
  tests/test_task_leads_newest_revision.py tests/test_context_task_context.py tests/test_recall_resolver_warm.py tests/test_subject_records.py \
  tests/test_read_page_title_budget.py tests/test_working_set_resolve.py
part 0 "what joins with other changes" 900 -n 4 --dist loadfile -o timeout=180 tests/test_release_agreement_store.py \
  $(ls tests/test_every_reading_mode_and_a_closed_folder.py tests/test_reading_modes_are_named.py 2>/dev/null)
part 0 "guards that read the repository" 1200 -n 4 --dist loadfile $(grep "^tests/" tests/pr_guard_modules.txt)

cat > /tmp/without.py <<'PY'
import sys
from pathlib import Path

CHANGES = {
    "the statement that Python stopped": (
        "read_door_shadow", " or ours.refused == _STOPPED and refused is None", ""),
    "the comparison of two equal refusals": (
        "read_door_shadow", " and refused is None\n    verdict", "\n    verdict"),
    "the mark of a recall that could not read memory": (
        "recall_summary", '        or (packet.get("abstention") or {}).get("reason") == _UNAVAILABLE\n', ""),
    "the step for a worker that was cut short": ("read_door_shadow", "read_door.CUT_SEARCH: WORKER_CUT,", ""),
    "what counts at once beside such a worker": (
        "read_door_shadow", "    if (alone or not all(map(lets_go or", "    if False and (alone or not all(map(lets_go or"),
    "the page that stays undecided": ("read_door_shadow", "*([reply_judge.GOVERNANCE] if more or around else [])", "*[]"),
    "the encoder's state beside the leads": (
        "recall_summary", '(packet.get("generation"), packet.get("turn_slice"))', '(packet.get("generation"),)'),
    "the time of a whole request": (
        "commands", "budget_seconds() if read_door_module.asked_again()", "budget_seconds() if False"),
    "the pause without the wait": ("read_door_ingress", "repeat.ms - repeat.waited", "repeat.ms"),
    "the wait for the titles": ("commands", "    find_module.await_compared_titles(vault_root)\n", ""),
    "the mark where the titles are borrowed": (
        "find", "            read_door.left_to_record(read_door.COLD_LEADS)\n", "            pass\n"),
    "the reason of a record that a commit hid": ("read_door_release", 'Pass("unrecorded_moved")', 'Pass("store_moved")'),
}
name, old, new = CHANGES[sys.argv[1]]
file = Path(f"src/evermatter/{name}.py")
text = file.read_text()
assert text.count(old) == 1, (name, text.count(old))
file.write_text(text.replace(old, new))
PY
without() {  # without REPAIR TESTS: the same tests on a tree that lacks one repair
  local repair=$1; shift
  "$PY" /tmp/without.py "$repair" || { BAD="$BAD [no change for $repair]"; return; }
  part 1 "RED EXPECTED without $repair" 900 -n 4 --dist loadfile -o timeout=180 "$@"
  git checkout -q HEAD -- src
}
without "the statement that Python stopped" $JUDGE
without "the comparison of two equal refusals" $JUDGE
without "the mark of a recall that could not read memory" $JUDGE
echo "left changed: $(git status --short -- src | wc -l)" >> /tmp/digest.txt

if ls tests/test_review_probe_*.py > /dev/null 2>&1; then
  timeout 900 "$PY" -m pytest -q -rfE -s --tb=short -n 0 tests/test_review_probe_{n,r}.py \
    -k "test_r1" > /tmp/probes.txt 2>&1
  {
    echo "== probes: exit $?"
    grep -E "^\.?((N[12]|Q1) [a-z]+ SUM|R1 SUM|S1|U2|V1) |^(FAILED|ERROR)|^E  |(passed|failed).* in " /tmp/probes.txt | sed -E "s/ in [0-9.]+s.*//" | cut -c1-230 | head -40
  } >> /tmp/digest.txt
fi

echo "== the real engine"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
part 0 "review tests of the door" 1200 -p conftest native/test_review_H1.py native/test_recheck_H1.py
part 0 "recalls through the door" 1500 -p conftest native/test_read_door_recall.py
part 0 "search parity" 1200 -p conftest native/test_search_parity.py
part 0 "recall parity" 1500 -p conftest native/test_recall_parity.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}" >> /tmp/digest.txt
echo; tail -c 8300 /tmp/digest.txt
[ -z "$BAD" ]
