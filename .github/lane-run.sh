set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }

cat > "$T/plant.py" <<'EDIT'
"""Replaces one text, which must be there exactly once."""
import sys
from pathlib import Path

file, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = file.read_text()
if text.count(old) != 1:
    sys.exit(f"found {text.count(old)} times")
file.write_text(text.replace(old, new))
EDIT

run() {  # NAME: the whole file on the debug engine
  EVERMATTER_READ_ENGINE_BINARY="$DEBUG" timeout 900 "$PY" -m pytest -q -rfE --tb=short -p conftest -n 4 \
    native/test_graph_context_parity.py > "$T/$1.txt" 2>&1
}

planted() {  # NAME FILE OLD NEW: the engine with one mistake must turn a test red
  local name=$1 file=native/read-engine/src/graph/$2 code
  stage "a planted mistake: $name"
  cp "$file" "$T/before"
  if "$PY" "$T/plant.py" "$file" "$3" "$4" && cargo build --locked --manifest-path $M > "$T/build.txt" 2>&1; then
    run planted; code=$?
    echo "PLANTED $name: exit $code (must be 1)"; [ $code = 1 ] || bad="$bad [$name]"
    grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed)|^=.*(passed|failed).*=$|[0-9]+ failed" "$T/planted.txt" | cut -c1-230 | sort -u | head -16
    grep -E "^E  " "$T/planted.txt" | cut -c1-300 | sort -u | head -4
  else
    echo "PLANTED $name: NOT PLACED"; bad="$bad [$name]"; grep -E -A8 "^error" "$T/build.txt" | head -30
  fi
  cp "$T/before" "$file"
}

stage "no mistake"
cargo build --locked --manifest-path $M > "$T/build.txt" 2>&1 || { grep -E -A14 "^error" "$T/build.txt" | head -80; exit 3; }
run clean; code=$?; echo "clean: exit $code (must be 0)"; [ $code = 0 ] || { bad=" [clean]"; grep -E "^(E  |FAILED)" "$T/clean.txt" | cut -c1-600 | head -30; }; tail -1 "$T/clean.txt"

planted "a relation is read without the type of its page" view.rs \
  '            page_type: &page_type,' '            page_type: &|| if false { page_type() } else { Ok(None) },'
planted "the profile keeps no relation out" walk.rs \
  'wanted && profile.allows(&relation, definition)' 'wanted && (true || profile.allows(&relation, definition))'
planted "an ended relation is current" view.rs \
  'set(metadata, "history", J::Bool(true));' 'let _ = J::Bool(true);'
planted "the walk looks past its budget" walk.rs \
  'budget.saturating_sub(inspected)' '(budget * 1000).saturating_sub(inspected)'
planted "the reply takes one edge more than the call allows" walk.rs \
  'if edges.len() >= most_edges {' 'if edges.len() > most_edges {'
planted "a line at the end of a link is taken for its page" view.rs \
  'if get(&edge.metadata, "target_resolution") != Some(&J::str("unresolved")) {' 'if false && get(&edge.metadata, "target_resolution").is_some() {'
planted "a replaced page still speaks" view.rs \
  '            if !self.pages.speaks(&page)? {' '            if false && !self.pages.speaks(&page)? {'

stage "end after $SECONDS s; mistakes that no test saw:${bad:- none}"
[ -z "$bad" ]
