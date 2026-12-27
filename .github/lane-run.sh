set -uo pipefail
cd "$W"
export CARGO_TARGET_DIR=$T/native-target PYTHONPATH=tests
say() { echo; echo "######## $* ($(date -u +%H:%M:%S))"; }

say cargo test
cargo test --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^test result|FAILED|failed|panicked|error|warning: unused" | head -60
say engine
set -e
bash native/notices.sh native/read-engine
uv build --wheel native/read-engine --out-dir "$T/wheels" 2>&1 | tail -3
wheel=$(echo "$T"/wheels/evermatter_core-*.whl)
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
folder=$(.venv/bin/python -c 'from evermatter import read_engine_client as c; print(c.engine_binary().parents[1])')
uv pip install --python .venv/bin/python --target "$folder" --no-deps --no-index "$wheel"
export EVERMATTER_READ_ENGINE_BINARY="$folder/bin/evermatter-read"
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt"
uv pip install --python .venv/bin/python onnx --constraints "$T/locked.txt" 2>&1 | tail -1
set +e
git status --short | head

pt() { .venv/bin/python -m pytest -q -p conftest "$@"; }

# drawn FIRST:COUNT SESSIONS MINUTES: the comparison of drawn recalls in four processes, and its sums.
drawn() {
  export EVERMATTER_DRAWN_LOG=$T/drawn-${1/:/-}.jsonl
  EVERMATTER_DRAWN_VAULTS=$1 EVERMATTER_DRAWN_SESSIONS=$2 timeout "$3m" .venv/bin/python -m pytest -q -p conftest -n 4 --dist worksteal \
    --durations=6 --tb=short native/test_recall_drawn.py > "$T/drawn.log" 2>&1
  echo "pytest ends with $?"
  tail -60 "$T/drawn.log" | cut -c1-700
  .venv/bin/python - "$EVERMATTER_DRAWN_LOG" <<'SUMS'
import collections, json, sys
rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
def sums(name, some):
    out = {"vaults": len(some)}
    for key in ("asked", "answered by the engine as Python does", "of these when asked again", "wrong", "fell back to Python",
                "refused by both", "pages that a rule hides"):
        out[key] = sum(row[key] for row in some)
    for key in ("why", "forms that fell back"):
        found = collections.Counter()
        for row in some:
            found.update(row[key])
        out[key] = dict(found.most_common())
    print("SUMS", name, json.dumps(out, ensure_ascii=False))
sums("all", rows)
for layout in ("root", "nested"):
    sums(layout, [row for row in rows if row["layout"] == layout])
for row in rows:
    if row["writes refused"]:
        print("writes refused", row["vault"], row["writes refused"])
    for one in row["found"][:12]:
        print("FOUND", one["repeat"], "step", one["step"], json.dumps(one["args"], ensure_ascii=False)[:700], "\n     ", one["wrong"][:1500])
SUMS
}

# fault NAME FILE OLD NEW TESTS...: one planted fault in a debug engine, and which tests see it.
fault() {
  local name=$1 file=$2 old=$3 new=$4
  shift 4
  say "fault: $name"
  .venv/bin/python - "$file" "$old" "$new" <<'PLANT' || return
import sys
path, old, new = sys.argv[1:]
text = open(path, encoding="utf-8").read()
assert text.count(old) == 1, (path, old, text.count(old))
open(path, "w", encoding="utf-8").write(text.replace(old, new))
PLANT
  if [[ $file = *.py ]]; then
    pt --tb=line "$@" 2>&1 | cut -c1-400 | tail -14
  elif cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/build.log" 2>&1; then
    EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read" pt --tb=line "$@" 2>&1 | cut -c1-300 | tail -14
  else
    echo "DOES NOT BUILD"; grep -E "^error" -A6 "$T/build.log" | head -30
  fi
  git checkout -q HEAD -- "$file"
}

say drawn, a small run
drawn 1:12 6 30

say the door
pt -s -k "stays_told or told_each_thing or in_the_shadow_and_through_the_door or refuses" native/test_read_door_recall.py 2>&1 \
    | grep -v "^== shadow" | cut -c1-2500 | tail -60

say the recall parity set
pt -n 4 --dist loadfile --tb=short native/test_recall_*parity.py native/test_recall_hunt.py native/test_recall_day_hunt.py \
    native/test_recall_behind.py native/test_review_R1.py native/test_review_R2.py native/test_review_R3.py native/test_review_R4.py \
    native/test_review_B1.py 2>&1 | cut -c1-400 | tail -40
say the tests in Python alone
pt -n 4 --tb=short tests/test_read_engine_literals.py tests/test_working_set_*.py tests/test_activation_conventions_referential.py \
    tests/test_read_engine_recall_steady.py tests/test_read_engine_settings.py tests/test_read_door_recall.py \
    tests/test_connector_boundary.py tests/test_domain_packs_*.py tests/test_scaffold_no_leak.py 2>&1 | cut -c1-400 | tail -30
.venv/bin/python scripts/validate-public-artifacts.py --repository 2>&1 | tail -5
uvx ruff check native/test_recall_drawn.py native/test_read_door_recall.py native/test_recall_parity.py src/evermatter/working_set_anaphora.py src/evermatter/read_engine_recall_state.py 2>&1 | tail -30

turn=native/read-engine/src/recall/turn.rs session=native/read-engine/src/recall/units/session.rs
words="native/test_recall_conversation_parity.py native/test_recall_units_parity.py"
fault "none, the control" $turn "    read.grammar.prepare();" "    read.grammar.prepare(); " $words
fault "the rules of the first frame stay" $turn "filter(|(held, _)| *held == digest)" "filter(|_| true)" $words
fault "any pattern will do" $turn "if !SHAPE.is_match(pattern) {" "if false && !SHAPE.is_match(pattern) {" $words
fault "a deadline is a plain date" $session "if !deadline.is_match(&fold::caseless(prefix)) &&" "if" $words
fault "a letter that folds otherwise is read" $session "if !prefix.chars().all(fold::settled) {" "if false {" $words
fault "no clause starts again" native/read-engine/src/recall/anaphora.rs "g.clause_restarts.contains(following)" "false" $words native/test_recall_parity.py

say end
