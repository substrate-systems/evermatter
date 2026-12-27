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
alone() { .venv/bin/python -m pytest -q -rf --tb=line "$@"; }
guard() { alone tests/test_read_engine_literals.py; }
kept() { alone tests/test_read_engine_recall_steady.py; }
unit() { cargo test --locked --manifest-path native/read-engine/Cargo.toml a_unit_is_dated 2>&1 | grep -E "^test |^test result|panicked|left|right|error"; }
talk() { pt -rf --tb=line native/test_recall_conversation_parity.py; }
few() { EVERMATTER_DRAWN_SESSIONS=2 pt -s -rfE --tb=line native/test_recall_drawn.py; }
logged() {
  EVERMATTER_DRAWN_LOG=$T/first.jsonl EVERMATTER_DRAWN_VAULTS=1:1 few
  .venv/bin/python -c 'import json, sys; [print("LOGGED", one["repeat"], one["step"], one["wrong"][:200]) for line in open(sys.argv[1]) for one in json.loads(line)["later"]]' "$T/first.jsonl"
}

say the tests in Python alone
.venv/bin/python -m pytest -q -rf -n 4 --tb=short tests/test_read_engine_literals.py tests/test_working_set_*.py \
    tests/test_activation_conventions_referential.py tests/test_read_engine_recall_steady.py tests/test_read_engine_settings.py \
    tests/test_read_door_recall.py tests/test_connector_boundary.py tests/test_domain_packs_*.py tests/test_scaffold_no_leak.py 2>&1 \
    | cut -c1-400 | tail -40
say the recall parity set
pt -n 4 --dist loadfile -rf --tb=short native/test_recall_*parity.py native/test_recall_hunt.py native/test_recall_day_hunt.py \
    native/test_recall_behind.py native/test_review_R1.py native/test_review_R2.py native/test_review_R3.py native/test_review_R4.py \
    native/test_review_B1.py 2>&1 | cut -c1-600 | tail -60
say turns whose reading hangs on what starts a clause again
.venv/bin/python - <<'PROBE'
from evermatter import working_set_anaphora as grammar
turns = [f"{verb} the {thing} and {rest}" for verb in ("Review", "Check", "Open", "Finish", "Update") for thing in ("draft", "plan", "list", "file")
         for rest in ("it is there", "it is due", "it is here", "not it", "not the other", "it", "not that one", "it was above")]
turns += ["Is it the plan and not the draft?", "It is the draft and not the plan", "What is due and not done?", "The plan and it"]
kept = grammar._CLAUSE_RESTARTS
for turn in turns:
    grammar._CLAUSE_RESTARTS = kept
    real = grammar.surface_analysis(turn)[1]
    grammar._CLAUSE_RESTARTS = frozenset()
    if (other := grammar.surface_analysis(turn)[1]) != real:
        print("PROBE", repr(turn), repr(real), "->", repr(other))
print("PROBE end")
PROBE

turn=native/read-engine/src/recall/turn.rs session=native/read-engine/src/recall/units/session.rs
state=src/evermatter/read_engine_recall_state.py pack=src/evermatter/vocabulary/packs/core/recall-grammar.json
cue=src/evermatter/working_set_currency.py drawn=native/test_recall_drawn.py
planted "words: none, the control" $turn "    read.grammar.prepare();" "    read.grammar.prepare(); " talk
planted "words: any pattern will do" $turn "if !SHAPE.is_match(pattern) {" "if false && !SHAPE.is_match(pattern) {" talk
planted "words: no clause starts again" native/read-engine/src/recall/anaphora.rs "g.clause_restarts.contains(following)" "false" talk
planted "words: the engine keeps the first words" $turn "filter(|(held, _)| held == sent)" "filter(|_| true)" talk
planted "date: none, the control" $session "if prefix.chars().any(fold::recent) {" "if prefix.chars().any(fold::recent)  {" unit
planted "date: a newer letter is read" $session "if prefix.chars().any(fold::recent) {" "if false {" unit
planted "date: a newer pictograph is refused" $session "if prefix.chars().any(fold::recent) {" "if !prefix.chars().all(fold::settled) {" unit
planted "guard: the cue has another word" $cue '(?:\bdue|\bby|' '(?:\bdue|\bowed|\bby|' guard
planted "guard: the cue has other flags" $cue '    re.IGNORECASE,
)


class CurrencyUnavailable' '    re.IGNORECASE | re.ASCII,
)


class CurrencyUnavailable' guard
planted "guard: the pack has a new class" $pack '  "articles": [' '  "joiners": ["plus"],
  "articles": [' guard
planted "guard: a clause of three words" $pack '["what", "time"]' '["what", "time", "now"]' guard
planted "guard: a class is not sent" $state ' "_ARTICLES",' '' guard
planted "guard: a class that the engine does not know" $state ' "_ARTICLES",' ' "_ARTICLES", "_LOCAL_MODIFIERS",' guard
planted "kept: the words of before a change" $state "if len(held) != len(now) or any(" "if not text or False and any(" kept
planted "kept: nothing" $state "if len(held) != len(now) or any(" "if True or any(" kept

say drawn, the vaults that always run
pt -s -rfE --tb=short $drawn 2>&1 | cut -c1-900 | tail -40
say drawn, a process that sees only a vault with a hiding rule
EVERMATTER_DRAWN_VAULTS=5:1 pt -s -rfE --tb=short $drawn 2>&1 | cut -c1-900 | tail -12
first='if not (wrong := harness.difference(packet, harness.at_one_time(packet, served.reply))):'
once='if not (wrong := harness.difference(packet, harness.at_one_time(packet, served.reply)) or ("" if first or step else "planted")):'
planted "drawn: the first ask differs" $drawn "$first" "$once" few
planted "drawn: the first ask differs in a run of its own" $drawn "$first" "$once" logged
planted "drawn: the engine hands everything back" $state '"deadline": deadline.pattern if' '"deadline": None if' few
git status --short | head

say the whole door
pt -s -rf --tb=short native/test_read_door_recall.py > "$T/door.txt" 2>&1
grep -v "^== shadow" "$T/door.txt" | cut -c1-900 | tail -160
grep -E "^(FAILED|ERROR)" "$T/door.txt" | cut -c1-200
tail -1 "$T/door.txt"
say drawn, a longer run
drawn 301:24 10 45
say end
