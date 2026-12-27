export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3300 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read
[ $rc = 0 ] && [ -x "$DEBUG" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$DEBUG
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local base=$T/base-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90) out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own --basetemp=$base "$@";; *) one --basetemp=$base "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'

cat > $T/judge.py <<'PY'
"""The verdict of one comparison. A case that compares nothing is told with the reasons of its steps, and is judged alone."""
import json, re, sys
from pathlib import Path
out = Path(sys.argv[1])
board = json.loads((out / "conformance.json").read_text())
audited = [name for name, audit in board["audits"].items() if audit["state"] == "different"]
silent = [line for line in board["broken"] if "Python made every save of it" in line]
idle = [line for line in board["broken"] if "made none of these saves" in line]
other = [line for line in board["broken"] if line not in silent + idle]
print("JUDGED", out.name, "steps", board["steps"], "matched", board["matched"], "different", board["different"], "audited different", audited,
      "silent", silent, "idle", idle, "other", other)
names = sorted({re.sub(r"^\S+ (\S+): .*", r"\1", line) for line in silent})
Path(sys.argv[2]).write_text("".join(name + "\n" for name in names))
raise SystemExit(bool(board["different"] or audited or other or not board["matched"]))
PY
compare() {  # NAME CASE...: both layouts, by the engine and by Python
  local name=$1 rc; shift
  within python -m write_conformance --candidate served $(printf -- '--case %s ' "$@") --out $T/$name > $T/$name.txt 2>&1; rc=$?
  echo "COMPARED $name exit $rc, at ${SECONDS} s"
  grep -aE "commits by Python|args_unported|log_rotation|registry_skew|page_unported|_busy|deadline|unplaced|derivation_behind" $T/$name.txt | cut -c1-1500
  python $T/judge.py $T/$name $T/$name.silent || RED="$RED $name"
}
compare together $(python -c 'from write_conformance.cases import CASES; print(*(case.id for case in CASES if "/meanwhile" in case.id))')
n=0; while read -r case; do n=$((n + 1)); compare alone-$n "$case" < /dev/null; [ ! -s $T/alone-$n.silent ] || { echo "SILENT ALONE TOO: $case"; RED="$RED silent-$n"; }; done < $T/together.silent
[ -s $T/together.silent ] || echo "NO CASE WAS SILENT"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-clock-h, $n cases judged alone"
