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
    for key in ("asked", "answered by the engine as Python does", "wrong", "wrong at the first ask alone", "fell back to Python",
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
    for kind, one in [("FOUND", one) for one in row["found"][:12]] + [("LATER", one) for one in row["later"][:12]]:
        print(kind, one["repeat"], "step", one["step"], json.dumps(one["args"], ensure_ascii=False)[:700], "\n     ", one["wrong"][:1500])
SUMS
}

# planted NAME FILE OLD NEW COMMAND...: one planted fault, and what the command says of it.
planted() {
  local name=$1 file=$2 old=$3 new=$4 binary=$EVERMATTER_READ_ENGINE_BINARY
  shift 4
  say "fault: $name"
  .venv/bin/python - "$file" "$old" "$new" <<'PLANT' || return
import sys
path, old, new = sys.argv[1:]
text = open(path, encoding="utf-8").read()
assert text.count(old) == 1, (path, old, text.count(old))
open(path, "w", encoding="utf-8").write(text.replace(old, new))
PLANT
  if [[ $file = *.rs && $1 != unit ]]; then
    binary=$CARGO_TARGET_DIR/debug/evermatter-read
    if ! cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/build.log" 2>&1; then
      echo "DOES NOT BUILD"; grep -E "^error" -A6 "$T/build.log" | head -30
      git checkout -q HEAD -- "$file"
      return
    fi
  fi
  EVERMATTER_READ_ENGINE_BINARY=$binary "$@" 2>&1 | cut -c1-420 | tail -14
  git checkout -q HEAD -- "$file"
}
say lint
bash native/lint.sh > "$T/lint.txt" 2>&1; echo "lint ends with $?"
grep -E "^(warning|error)" -A5 "$T/lint.txt" | cut -c1-200 | tail -60
cargo build --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_DEBUG_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
for part in recalls doors; do
  say "part $part"
  .venv/bin/python native/run_tests.py "$part" > "$T/part.txt" 2>&1; echo "part $part ends with $?"
  grep -E "^(FAILED|ERROR)|^drawn recalls|^[0-9]+ (passed|failed)|^=+ .*(passed|failed)" "$T/part.txt" | cut -c1-600
  grep -vE "^\.+|^$" "$T/part.txt" | cut -c1-500 | tail -45
done
for number in 1 2 3 4 5; do
  say "drawn vault $number alone"
  EVERMATTER_DRAWN_VAULTS=$number:1 pt -s -rf --tb=short native/test_recall_drawn.py 2>&1 | grep -E "^drawn recalls|passed|failed|^FAILED|^ERROR|proves nothing" | cut -c1-600
done
say python only
PYTHONPATH= .venv/bin/python -m pytest -q -rf --tb=short tests/test_ci_reliability_contract.py tests/test_read_engine_literals.py tests/test_read_engine_recall_steady.py 2>&1 | cut -c1-500 | tail -30
say scoreboard
PYTHONPATH=benchmarks timeout 30m .venv/bin/python -m read_conformance --compare benchmarks/read_conformance/baseline.json > "$T/board.txt" 2>&1; echo "scoreboard ends with $?"
tail -25 "$T/board.txt" | cut -c1-400

few() { pt -rfE --tb=line native/test_recall_drawn.py; }
four() { pt -rfE --tb=line -n 4 --dist worksteal native/test_recall_drawn.py; }
planted "the engine hands everything back, one process" src/evermatter/read_engine_recall_state.py '"deadline": deadline.pattern if' '"deadline": None if' few
planted "the engine hands everything back, four processes" src/evermatter/read_engine_recall_state.py '"deadline": deadline.pattern if' '"deadline": None if' four
# trial NAME WHAT-THE-ENGINE-STILL-REFUSES: what an engine gets wrong that answers a recall with this argument as if it had none.
trial() {
  say "trial: the engine reads past $1"
  git checkout -q HEAD -- native
  .venv/bin/python - "$1" "$2" <<'TRIAL' || return
import re, sys
name, rest = sys.argv[1:]
for path, old, new in (
    ("native/read-engine/src/recall/asked.rs", 'const WHOLE: [&str; 4] = ["anchor", "pending_write_refs", "include_timings", "purpose"];',
     f'const WHOLE: [&str; 3] = [{rest}];'),
    ("native/test_recall_drawn.py", 'for name in ("anchor", "purpose", "pending_write_refs")}',
     'for name in ("anchor", "purpose", "pending_write_refs") if name != "%s"}' % name),
    ("native/test_recall_drawn.py", f'("{name}", 0.', f'("{name}", 0.6 + 0.'),
):
    text = open(path, encoding="utf-8").read()
    assert text.count(old) == 1, (path, old, text.count(old))
    open(path, "w", encoding="utf-8").write(text.replace(old, new))
TRIAL
  if ! cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/build.log" 2>&1; then
    echo "DOES NOT BUILD"; grep -E "^error" -A6 "$T/build.log" | head -30
  else
    EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read drawn "$3" 8 15 | grep -E "^SUMS all|^FOUND|^LATER|^ {6}|^E  |^ERROR|passed|failed" | cut -c1-900 | head -40
  fi
  git checkout -q HEAD -- native
}

say the floor of before on the same draws
sed -i 's/if total.vaults > 4 else min(could, 1)/if True else 0/' native/test_recall_drawn.py
git diff --stat | tail -1
git -c user.name=job -c user.email=job@example.invalid commit -qam "the floor of before"; git log --oneline -2
trial anchor '"pending_write_refs", "include_timings", "purpose"' 401:12
git reset -q --hard HEAD^
trial anchor '"pending_write_refs", "include_timings", "purpose"' 401:12
trial anchor '"pending_write_refs", "include_timings", "purpose"' 441:24
git status --short | head
say end
