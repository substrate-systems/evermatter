set -eu -o pipefail
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$T/target}"
m=native/read-engine/Cargo.toml
src=native/read-engine/src/resident/matrix/small_index.rs
tests=${src%.rs}/tests.rs
cp "$src" "$T/source"
cp "$tests" "$T/tests"
restore_sources() {
  cp "$T/source" "$src"
  cp "$T/tests" "$tests"
}
trap restore_sources EXIT
module_tests() {
  cargo test --locked --manifest-path "$m" "resident::matrix::small_index::tests::$1" -- --test-threads=1 --nocapture
}

echo 'Red control: leave out the second ranking in the disposable test build'
sed -i 's/item.rank = item.code.estimate(\&table);/let _ = item.code.estimate(\&table);/' "$src"
if module_tests both_rankings 2>&1 | tee "$T/bits"; then
  tail -20 "$T/bits"; exit 1
fi
tail -24 "$T/bits" | cut -c1-220
grep -q '0 passed; 1 failed' "$T/bits"

echo 'Red controls: omit admission, the batch snapshot check and validation of finalist vectors'
restore_sources
sed -i -e 's/if !admitted(path)? {/if !admitted(path)? \&\& false {/' \
  -e '/fn batch(/,$s/if snapshot(\&tx, \&self.source)? != self.token {/if false {/' \
  -e 's/if seen\[at\] || Code::read(blob, \&self.mean)? != \*item.code {/if seen[at] {/' "$src"
if module_tests '' 2>&1 | tee "$T/rows" | cut -c1-220; then
  tail -20 "$T/rows"; exit 1
fi
grep -E 'panicked at|^    resident::|test result:' "$T/rows" | cut -c1-190
for name in hidden_matches a_save_during a_different_vault corrupt_or_missing; do
  grep -q "^    resident::matrix::small_index::tests::$name" "$T/rows"
done

echo 'Green: unmodified engine tests'
restore_sources
git diff --exit-code -- "$src" "$tests"
module_tests '' 2>&1 | tee "$T/green"
grep -Eq '[1-9][0-9]* passed; 0 failed' "$T/green"
echo 'Check lint output on this module'
cargo clippy --locked --manifest-path "$m" --all-targets --message-format=short > "$T/check" 2>&1 || { tail -30 "$T/check"; exit 1; }
if grep 'resident/matrix/small_index' "$T/check"; then exit 1; fi

echo 'Export only the invented fixture and the test results to a second scorer'
export COMPARISON="$T"
python - "$tests" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text()
needle = 'assert_eq!(rows.len(), FINALISTS);'
assert s.count(needle) == 1
p.write_text(s.replace(needle, needle + """
            let dir = std::path::PathBuf::from(std::env::var("COMPARISON").unwrap());
            if !filtered && topic == 0 {
                v.writer.execute("VACUUM INTO ?", [dir.join("fixture.db").to_str().unwrap()]).unwrap();
            }
            let hits: Vec<_> = rows.iter().map(|r| (r.path.as_ref(), r.chunk, r.score)).collect();
            let found = serde_json::to_string(&(filtered, q.as_slice(), hits)).unwrap();
            std::fs::write(dir.join(format!("question-{filtered}-{topic}.json")), found).unwrap();
"""))
PY
module_tests both_rankings
python - <<'PY'
import os, json, sqlite3
from pathlib import Path
import numpy as np
root = Path(os.environ["COMPARISON"])
db = sqlite3.connect(root / "fixture.db")
keys, values = [], []
for path, chunk, blob in db.execute("SELECT file_path, chunk_idx, vector FROM chunks ORDER BY file_path, chunk_idx"):
    keys.append((path, chunk))
    values.append(np.frombuffer(blob, "<f4"))
matrix = np.stack(values)
questions = sorted(root.glob("question-*.json"))
assert len(questions) == 6
for file in questions:
    filtered, q, rows = json.loads(file.read_text())
    scores = matrix @ np.array(q, dtype=np.float32)
    full = {k: v for k, v in zip(keys, scores) if not filtered or k[0][-1] not in '01'}
    truth = sorted(full, key=full.get, reverse=True)
    found = [(p, c) for p, c, _ in rows]
    assert len(set(found)) == 1000
    assert all(abs(float(full[p,c])-s) < 1e-6 for p,c,s in rows)
    def pages(keys):
        return set(list(dict.fromkeys(p for p, c in keys))[:10])
    ten = len(pages(found) & pages(truth))
    def recall(k):
        return len(set(found[:k]) & set(truth[:k]))
    print(file.name, "full", len(truth), "scores", len(rows), "pages", ten, "rows", recall(10), recall(150))
    assert ten == recall(10) == 10 and recall(150) >= 144
PY
