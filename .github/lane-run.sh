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
arm() { local n out rc; for n in 1 2 3; do out=$T/$1-$n.txt
  TMPDIR=$T timeout -s INT -k 60 600 python -m pytest -p conftest -q --tb=short -rfs --timeout=580 native/test_save_route.py -k "queued_save_is_made_once" > $out 2>&1; rc=$?
  { echo "== $1, time $n: exit $rc, at ${SECONDS} s"; grep -aE "^native/test_save_route.py:[0-9]+|^E   [A-Za-z]*(Error|Exception|Failed|assert)|^FAILED| passed| failed" $out | cut -c1-260 | head -12; } | tee $out.said; done; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; exit 1; }
export LD_PRELOAD
build sound
arm sound
swap $S/boundary.rs '        let read = fs::read_to_string(generation)' '        if !generation.as_os_str().is_empty() { return; }
        let read = fs::read_to_string(generation)' || exit 1
build advance
arm advance
git checkout -q HEAD -- $S && git diff --stat HEAD -- $S
swap $S/permission.rs 'if !found.insert(Target::Folder(folder))' 'if found.insert(Target::Folder(folder))' || exit 1
build upper
arm upper
echo '== the table again'; cat $T/*.said
echo END OF THE TABLE
