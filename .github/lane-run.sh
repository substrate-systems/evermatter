export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4200 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
S=native/read-engine/src/save
nproc
( while sleep 120; do echo "still running, at $(date +%T)"; done ) & BEAT=$!
trap 'kill $BEAT' EXIT
build() {
  { cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; local rc=$?
  export RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
  export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
  [ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^error" $T/build.txt | head -80; echo "RED: NO ENGINE for $1"; exit 1; }
  echo "BUILT: $1, at ${SECONDS} s, $(sha256sum < $RELEASE | cut -c1-12)"
}
swap() { python - "$@" <<'SWAP'
import sys
from pathlib import Path
file, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = file.read_text(encoding="utf-8")
assert text.count(old) == 1, (str(file), old, text.count(old))
file.write_text(text.replace(old, new), encoding="utf-8")
print("PLANTED", file.name, new)
SWAP
}
line() { local arm=$1 left=$((END - $(date +%s))); shift; [ $left -gt 20 ] || { echo "CUT: no time for $arm $*"; return 1; }
  local out=$T/$arm-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-80).txt rc began=$(date +%s)
  TMPDIR=$T timeout -s INT -k 60 $left python -m pytest -p conftest -q --tb=short -rfs --timeout=900 "$@" > $out 2>&1; rc=$?
  { echo "== $arm: $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $out | cut -c1-500 | head -60; } > $out.said; cat $out.said; return $rc; }
export -f line
arm() { xargs -d '\n' -P 4 -I {} bash -c "line $1 {}" <<'PARTS'
native/test_save_commit.py
native/test_save_route.py
native/test_save_commit_hostile.py
native/test_race_S2b.py
PARTS
  echo "ARM $1 ENDS, at ${SECONDS} s"; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; exit 1; }
export LD_PRELOAD
swap $S/boundary.rs '        let read = fs::read_to_string(generation)' '        if !generation.as_os_str().is_empty() { return; }
        let read = fs::read_to_string(generation)' || exit 1
build advance
arm advance
git checkout -q HEAD -- $S && git diff --stat HEAD -- $S
swap $S/permission.rs 'if !found.insert(Target::Folder(folder))' 'if found.insert(Target::Folder(folder))' || exit 1
build upper
arm upper
echo '== every failed test'; for f in $T/*.said; do head -1 $f; grep -aE '^(FAILED|ERROR)' $f; done | cut -c1-300
echo END OF THE TABLE
