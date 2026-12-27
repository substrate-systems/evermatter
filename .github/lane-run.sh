export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4500 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
python - <<'PY'
from pathlib import Path
p = Path("native/read-engine/src/note/mod.rs"); t = p.read_text()
old = """    #[cfg(test)]
    eprintln!("{}: {}", std::panic::Location::caller(), reason.as_str());
"""
assert t.count(old) == 1
p.write_text(t.replace(old, """    {
        use std::io::Write as _;
        let at = format!("WHY {}: {}\\n", std::panic::Location::caller(), reason.as_str());
        let file = std::env::var("EVERMATTER_WHY").unwrap_or("/tmp/packs-why.txt".into());
        let _ = std::fs::OpenOptions::new().create(true).append(true).open(file).and_then(|mut f| f.write_all(at.as_bytes()));
        eprint!("{at}");
    }
"""))
PY
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own "$@";; *) one "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
drawn() {  # KIND LAYOUT COUNT: that many cases of one kind on a copy of an invented vault, each made by Python and by the engine
  local d=$T/draw-$1-$2 rc began; began=$(date +%s); mkdir -p "$d"
  { python -m write_conformance child --work "$d/copy" --build open --layout "$2" &&
    within python -m write_conformance --draw "$3" --only "$1" --candidate served --check --vault "$d/copy/vault" \
      --state-root "$d/copy/state" --out "$d/out" --seconds 1500; } > "$d/log.txt" 2>&1; rc=$?
  echo "== draw $1 $2: exit $rc, $(($(date +%s) - began)) s"
  grep -aE "^cases|: [0-9]+ equal|Error|write_conformance:" "$d/log.txt" | cut -c1-500 | head -20
  [ $rc = 0 ] || tail -15 "$d/log.txt" | cut -c1-400
  return $rc
}
part() { case $1 in draw\ *) set -- $1; drawn "$2" "$3" "$4";; *) eval "line $1";; esac; }
export -f drawn part
xargs -d '\n' -P 4 -I {} bash -c 'part "{}"' > $T/five.txt 2>&1 <<'PARTS'
native/test_save_withdrawal.py -k one_save_of_each
draw move root 12
draw move nested 12
draw move_back nested 12
draw pack_export root 60
draw delete root 60
draw classification root 60
PARTS
[ $? = 0 ] || RED="$RED five"
python - "$T" <<'PY'
import json, sys
from collections import Counter
from pathlib import Path
rest = open(sys.argv[1] + "/rest.txt", "w")
for path in sorted(Path(sys.argv[1]).glob("draw-*/out/conformance.json")):
    a, name = json.loads(path.read_text()), path.parent.parent.name
    cases = [json.loads(line) for line in (path.parent / "cases.jsonl").read_text().splitlines()]
    by_python = {step.removesuffix(" nested") for names in a["uncompared_reasons"].values() for step in names}
    unequal = {step.removesuffix(" nested") for found in a["classes"].values() for step in found["steps"]}
    last = Counter()
    for case in cases:
        step = f"{case['id']}#{len(case['steps']) - 1}"
        last["different" if step in unequal else "by_python" if step in by_python else "core_equal"] += 1
    print("FAILED why LAST-SAVES", name, dict(last), "steps/matched/diff/uncompared/broken",
          *(a[k] for k in ("steps", "matched", "different", "uncompared")), len(a["broken"]), flush=True)
    for reason, names in a["uncompared_reasons"].items(): print("FAILED why PYTHON", file=rest, flush=True, *(name, reason, len(names), names[:8],))
    for cls, found in list(a["classes"].items())[:3]: print("FAILED why CLASS", file=rest, flush=True, *(name, cls, found["diffs"], str(found["example"])[:200], found["steps"][:2],))
    for line in a["broken"][:4]: print("FAILED why BROKEN", file=rest, flush=True, *(name, str(line)[:420],))
    print("AUDIT", name, json.dumps(a["audits"])[:500])
PY
sort /tmp/packs-why.txt 2>/dev/null | uniq -c | sort -rn | head -12 | sed "s/^/FAILED why place: /"
grep -rahoE "WHY native[^ ]* [a-z_]+|WHY src[^ ]* [a-z_]+" "$T" --include=*.log 2>/dev/null | sort | uniq -c | sort -rn | head -8 | sed "s/^/FAILED why logged: /"
grep -a "CLASS" "$T/rest.txt" | cut -c1-600 | head -9
grep -a "BROKEN" "$T/rest.txt" | cut -c1-500 | head -10
grep -a "PYTHON" "$T/rest.txt" | grep export | cut -c1-420 | head -4
# The answer of the cloud keeps these lines alone.
grep -aE "^== |^E  .*(saves of|Error)|CUT" $T/five.txt | cut -c1-280 | head -16 | sed "s/^/FAILED why part: /"
grep -aE " passed| failed" $T/five.txt | head -3

if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: five"
