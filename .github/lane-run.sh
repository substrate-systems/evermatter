export UV_PYTHON=3.13
set -uo pipefail
cd "$W"
export CARGO_TARGET_DIR=$T/native-target PYTHONPATH=tests
say() { echo; echo "######## $* ($(date -u +%H:%M:%S))"; }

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

say the planted engine
.venv/bin/python - <<'PLANT'
path = "native/read-engine/src/recall/mod.rs"
text = open(path, encoding="utf-8").read()
door = "    if frame.left_by.is_some() {"
assert text.count(door) == 1
rule = "    if !frame.files.activation.is_empty() {\n        return Err(Reason::Governance);\n    }\n"
open(path, "w", encoding="utf-8").write(text.replace(door, rule + door))
PLANT
git diff --stat | cat
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
rm -f "$EVERMATTER_READ_ENGINE_BINARY"
cargo build --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
say the drawn test as it is now
drawn 1:5 4 10 > "$T/now.txt" 2>&1; grep -E "^pytest ends|^SUMS all|^FOUND|passed|failed|AssertionError" "$T/now.txt" | cut -c1-500
grep -A1 "^FOUND" "$T/now.txt" | grep "^  " | sort | uniq -c
rm -f "$T"/drawn-1-5.jsonl
sed -i 's/if served.reason == "governance" and not self.hidden:/if False:/' native/test_recall_drawn.py
git diff --stat | cat
say the drawn test as it was before
drawn 1:5 4 10 > "$T/before.txt" 2>&1; grep -E "^pytest ends|^SUMS all|^FOUND|passed|failed|AssertionError" "$T/before.txt" | cut -c1-500
say end
