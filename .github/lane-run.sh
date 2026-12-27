export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" M=native/read-engine/Cargo.toml S=native/read-engine/src/save T=$(mktemp -d /tmp/t.XXX) RED=
export TMPDIR=$T
swap() { python - "$@" <<'SWAP'
import sys
from pathlib import Path
file, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = file.read_text(encoding="utf-8")
assert text.count(old) == 1, (str(file), old, text.count(old))
file.write_text(text.replace(old, new), encoding="utf-8")
SWAP
}
crate() { timeout -k 5 400 cargo test --locked --manifest-path $M "$@" > $T/out.txt 2>&1; }
said() { grep -aE "^test .*FAILED|^test result|^error" $T/out.txt | sort -u | cut -c1-200 | head -30; }
fault() { # NAME FILE OLD NEW
  swap $S/$2 "$3" "$4" || { echo "NOT PLANTED: $1"; RED="$RED $1"; return; }
  crate save::; local rc=$?
  if grep -aqE "^error" $T/out.txt && ! grep -aq "^test result" $T/out.txt; then echo "DOES NOT BUILD: $1"; grep -aE -A9 "^error" $T/out.txt | head -20; RED="$RED $1"
  elif [ $rc = 0 ]; then echo "UNNOTICED: $1"
  else echo "NOTICED: $1 (exit $rc)"; fi
  said; echo "-- at ${SECONDS} s"
  git checkout -q HEAD -- $S; touch $S/*.rs
}
crate; rc=$?; echo "SOUND, the whole crate: exit $rc"; said; grep -aE -A9 "^(warning|error)" $T/out.txt | head -60; echo "-- at ${SECONDS} s"
[ $rc = 0 ] || { grep -aE -B2 -A12 "panicked" $T/out.txt | head -80; RED="$RED sound"; }
grep -aq "^test result" $T/out.txt || exit 1
BIN=$(sed -n 's/.*unittests src.main.rs (\(.*\)).*/\1/p' $T/out.txt | tail -1); BIN=$(realpath "$BIN"); [ -x "$BIN" ] || { echo 'NO TEST BINARY'; exit 1; }; echo "$BIN" | sed 's/.*deps/deps/'
bad=0; for n in $(seq 40); do (cd native/read-engine && timeout 100 $BIN save:: > $T/again.txt 2>&1) || { bad=$((bad+1)); tail -c 500 $T/again.txt; }; done; echo "SOUND, save:: 40 times: $bad failed, at ${SECONDS} s"
[ $bad = 0 ] || RED="$RED flaky"
fault lock-always-true boundary.rs 'unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) == 0 }' 'let _ = (file.as_raw_fd(), how | libc::LOCK_NB); true'
fault lock-always-false boundary.rs 'unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) == 0 }' 'let _ = (file.as_raw_fd(), how | libc::LOCK_NB); false'
fault lock-equal-to-unequal boundary.rs 'libc::LOCK_NB) == 0' 'libc::LOCK_NB) != 0'
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "END OF THE FAULTS"
