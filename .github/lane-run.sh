export UV_PYTHON=3.13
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
say versions
.venv/bin/python --version
few() { pt -rfE --tb=line native/test_recall_drawn.py; }
paths() { PYTHONPATH= .venv/bin/python -m pytest -q -rf --tb=line tests/test_ci_reliability_contract.py -k "builds_the_engine or builds_it_on"; }
door='    if frame.left_by.is_some() {'
every=$'    if !frame.files.activation.is_empty() {\n        return Err(Reason::Governance);\n    }\n    if frame.left_by.is_some() {'
say control: the drawn recalls
few 2>&1 | tail -3
planted "an engine that leaves every recall to a rule" native/read-engine/src/recall/mod.rs "$door" "$every" few
sed -i 's/if served.reason == "governance" and not self.hidden:/if False:/' native/test_recall_drawn.py
git diff --stat | cat
planted "the same, as the drawn test was before" native/read-engine/src/recall/mod.rs "$door" "$every" few
git checkout -q HEAD -- native/test_recall_drawn.py
say control: the paths that build the engine
paths 2>&1 | tail -3
planted "the words of a recall build no engine" scripts/ci_change_scope.py ' "src/evermatter/vocabulary/packs/core/recall-grammar.json",' '' paths
git status --short | head
say lint
bash native/lint.sh > "$T/lint.txt" 2>&1; echo "lint ends with $?"
cargo build --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_DEBUG_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
say drawn, a longer run
drawn 501:12 8 20
for part in recalls doors; do
  say "part $part"
  .venv/bin/python native/run_tests.py "$part" > "$T/part.txt" 2>&1; echo "part $part ends with $?"
  grep -vE "^\.+|^$" "$T/part.txt" | cut -c1-500 | tail -25
done
only="tests/test_ci_reliability_contract.py tests/test_read_engine_literals.py tests/test_read_engine_recall_steady.py tests/test_read_door_recall.py"
say python only, 3.13
PYTHONPATH= .venv/bin/python -m pytest -q -rf --tb=short $only 2>&1 | cut -c1-400 | tail -15
say python only, 3.11
UV_PROJECT_ENVIRONMENT=$T/venv311 UV_PYTHON=3.11 uv sync --frozen 2>&1 | tail -1
"$T/venv311/bin/python" --version
PYTHONPATH= "$T/venv311/bin/python" -m pytest -q -rf --tb=short $only 2>&1 | cut -c1-400 | tail -15
say specs
source infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- 2>&1 | tail -5
say end
