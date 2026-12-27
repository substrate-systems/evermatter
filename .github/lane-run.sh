# The tests of the read door's judge, the same tests without each of its repairs, and the real engine.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
BAD=""

part() {  # part EXPECTED NAME SECONDS PYTEST-ARGS: the counts, and each red test with the first lines of its reason
  local expected=$1 name=$2 limit=$3 from=$SECONDS code; shift 3
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1
  code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  # Red has to mean failed tests: 1 is that, and nothing else is.
  [ "$code" = "$expected" ] || { echo "NOT AS EXPECTED: $name wanted $expected"; BAD="$BAD [$name]"; }
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 4' | head -40
}

echo "== openspec"
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- > /tmp/gate.txt 2>&1
gate=$?
tail -3 /tmp/gate.txt; echo "openspec gate $gate"
[ "$gate" = 0 ] || BAD="$BAD [openspec]"

export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
CHANGED="tests/test_read_door_recall.py tests/test_read_door_judge_parts.py tests/test_read_door_shadow.py tests/test_read_door_serve.py
  tests/test_read_page_title_budget.py tests/test_subject_records.py"
part 0 "the changed files" 900 -n 4 --dist loadfile -o timeout=180 $CHANGED
part 0 "the door's other files" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_release_store.py tests/test_vocabulary_delta.py \
  tests/test_read_door_on.py tests/test_read_door_search.py tests/test_recall_reply_fits.py
part 0 "titles, leads and methods" 900 -n 4 --dist loadfile -o timeout=180 tests/test_title_links.py tests/test_source_closure.py \
  tests/test_task_leads_newest_revision.py tests/test_context_task_context.py tests/test_recall_resolver_warm.py
part 0 "guards that read the repository" 600 tests/test_scaffold_no_leak.py tests/test_ci_reliability_contract.py tests/test_vault_store_table_registry.py

cat > /tmp/without.py <<'PY'
import sys
from pathlib import Path

LET_GO = "if (alone or not all(map(lets_go or (lambda _name: False), beyond)) or _withheld_there("
CHANGES = {
    "the step for a worker without titles": (
        ("read_door_shadow", "    if recall and any(read_door.mark({\"kind\": kind}) in (known or ()) for kind in (read_door.COLD_TITLES",
         "    if False and any(read_door.mark({\"kind\": kind}) in (known or ()) for kind in (read_door.COLD_TITLES"),),
    "the word that such a pair stays as it is": (("read_door_shadow", "                    unjudged=True)", "                    unjudged=False)"),),
    "what counts at once beside such a worker": (("read_door_shadow", LET_GO, LET_GO.replace("if (", "if False and (")),),
    "the wait for the titles": (("commands", "    find_module.await_compared_titles(vault_root)\n", ""),),
    "the two marks": (("page_names", "read_door.left_to_record(read_door.COLD_LEADS)", "pass"),
                      ("subject_records", "read_door.left_to_record(read_door.COLD_LEADS)", "pass")),
    "the witness before the notices": (
        ("command_surface", "    note_fit(proof, reply, bool(fitted.cut))\n    return notices.send(reply, form)",
         "    reply = notices.send(reply, form)\n    note_fit(proof, reply, bool(fitted.cut))\n    return reply"),),
    "the look at what came after the fit": (
        ("read_door_shadow", "            read_door.since_fit(ours.result, known or []), read_door.since_fit(theirs.result, engine_marks), proved_fit=True)",
         "            {}, {}, proved_fit=True)"),),
}
for name, old, new in CHANGES[sys.argv[1]]:
    file = Path(f"src/evermatter/{name}.py")
    text = file.read_text()
    assert text.count(old) == 1, (name, text.count(old))
    file.write_text(text.replace(old, new))
PY
for repair in "the step for a worker without titles" "the word that such a pair stays as it is" "what counts at once beside such a worker" \
    "the wait for the titles" "the two marks" "the witness before the notices" "the look at what came after the fit"; do
  "$PY" /tmp/without.py "$repair" || BAD="$BAD [no change for $repair]"
  part 1 "RED EXPECTED without $repair" 900 -n 4 --dist loadfile -o timeout=180 $CHANGED
  git checkout -q HEAD -- src
done
echo "left changed: $(git status --short -- src | wc -l)"

if ls tests/test_review_probe_*.py > /dev/null 2>&1; then
  timeout 900 "$PY" -m pytest -q -rfE -s --tb=short -n 0 tests/test_review_probe_{a,b,c,e,h,k,x,y}.py \
    -k "test_p1 or test_p2 or test_p5 or test_q1 or test_r1 or test_r2 or test_k1 or test_v1 or test_z1 or test_z2 or test_k2 or test_n1 or test_x2 or test_x3 or test_y1 or test_y2" \
    > /tmp/probes.txt 2>&1
  echo "== probes: exit $?"
  grep -E "^\.?(P[0-9]|Q1|R[0-9]|K[0-9]|V1|Z[0-9]|N1|X[0-9]|Y1)|^(FAILED|ERROR)|^E  |(passed|failed).* in " /tmp/probes.txt | cut -c1-420 | head -220
fi

echo "== the real engine"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
part 0 "review tests of the door" 1200 -p conftest native/test_review_H1.py native/test_recheck_H1.py
part 0 "recalls through the door" 1500 -p conftest native/test_read_door_recall.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]
