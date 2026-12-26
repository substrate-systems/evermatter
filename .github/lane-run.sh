export T="${T:-$(mktemp -d)}" CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 4500 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR="$T/ct" timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
line() { local out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); one "$@" > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
plain tests/test_write_conformance.py -k 'title_index or delayed_title or filesystem_inode or the_command_that_made or second_fault or counter_that_each or second_command' > "$T/targeted.txt" 2>&1; said targeted $?
OLD=09e8b0187ef0185ea4c5b7745d4ac139f9936165
git cat-file -e "$OLD^{commit}" 2>/dev/null || git fetch -q origin "$OLD" || { echo "THE OLD FILES ARE NOT THERE"; RED="$RED old-files"; }
REAL=$(python -c 'from evermatter import state_paths; print(state_paths.platform_default_state_root())'); ls -d "$REAL" 2>/dev/null && echo "the state root of the account is there before the tests that follow"
for turn in 1 2; do plain tests/test_foreign_commits.py > $T/alone$turn.txt 2>&1; rc=$?; echo "test_foreign_commits alone, turn $turn: exit $rc, $(grep -aE ' passed| failed' $T/alone$turn.txt | tail -1)"; [ $rc = 0 ] || { RED="$RED foreign-commits-$turn"; grep -aE "^E  |^FAILED|^ERROR|^_+ ERROR" $T/alone$turn.txt | cut -c1-400 | head -20; }
  [ ! -e "$REAL" ] || { echo "IN THE STATE ROOT OF THE ACCOUNT AFTER TURN $turn:"; find "$REAL" | head -40; RED="$RED unexpected-state-$turn"; }; done
KINDS="--layout root"; for c in add_observation/plain create_note/plain supersede_note/plain edit_note/replace_text edit_note/edit_observation save_episode/new_and_revised add_record/plain edit_record/plain add_plan_item/plain edit_plan_item/plain change_records/retract manage_memory_file/append; do KINDS="$KINDS --case $c"; done
mkdir -p "$T/ct/old"
git archive HEAD src benchmarks tests native | tar -x -C "$T/ct/old" || exit 1
for f in src/evermatter/vault_store/foreign_commits.py src/evermatter/collection_store/runtime.py src/evermatter/due_state.py; do git show "$OLD:$f" > "$T/ct/old/$f" || exit 1; done
twins() { (cd "$2" && PYTHONPATH="$2/src:$2/benchmarks:$2/tests:$2/native" within python -m write_conformance --candidate $3 $KINDS --out $T/twins-$1) > $T/twins-$1.txt 2>&1; echo "twins-$1 exit $?" > $T/twins-$1.rc; }
twins python "$PWD" python & twins served "$PWD" served & twins oldfollow "$T/ct"/old served & wait
for name in python served oldfollow; do echo "=== $(cat $T/twins-$name.rc), at ${SECONDS} s"; cut -c1-420 $T/twins-$name.txt | head -70; done
[ "$(cat $T/twins-python.rc)" = "twins-python exit 0" ] || RED="$RED twins-python"; [ "$(cat $T/twins-served.rc)" = "twins-served exit 0" ] || RED="$RED twins-served"
[ "$(cat $T/twins-oldfollow.rc)" = "twins-oldfollow exit 1" ] && grep -q "due-state-emission" $T/twins-oldfollow.txt || { echo "THE COMPARISON DOES NOT SEE THE OLD COUNT"; RED="$RED twins-oldfollow"; }
python - "$T" <<'PY'
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
d=defaultdict(Counter)
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    a=json.loads(path.read_text())
    if not isinstance(a,dict) or 'by_save' not in a:continue
    print("REPORT",path.relative_to(sys.argv[1]),a["source"]["candidate"],"steps/matched/diff/uncompared/broken",*(a[k] for k in ("steps","matched","different","uncompared")),len(a["broken"]),list(a["classes"])[:5],flush=True)
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY

if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: twins"
