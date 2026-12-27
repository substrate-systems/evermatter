export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 2700 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$DEBUG" ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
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
# Time each read that has the short allowance, and leave the allowance as it is.
python - <<'PY'
from pathlib import Path
path = Path("src/evermatter/writer_lease.py")
text = path.read_text()
old = "    def _foreground_rows(\n"
assert text.count(old) == 1
timed = '''    def _foreground_rows(self, sql, parameters, *, subject, deadline=None):
        import json, sys, threading
        def others():
            names, me, said = {thread.ident: thread.name for thread in threading.enumerate()}, threading.get_ident(), []
            for ident, frame in frames.items():
                if ident != me and frame.f_code.co_name not in ("wait", "select", "get", "_worker", "accept", "poll"):
                    said.append(f"{names.get(ident)}:{Path(frame.f_code.co_filename).name}:{frame.f_code.co_name}")
            return sorted(said)[:6]
        frames, began = sys._current_frames(), (time.monotonic(), time.thread_time(), time.process_time())
        ended = "read"
        try:
            return self._timed_rows(sql, parameters, subject=subject, deadline=deadline)
        except BaseException as error:
            ended = type(error).__name__
            raise
        finally:
            wall, own, all_of_it = (round((now - then) * 1000, 2) for now, then in zip(
                (time.monotonic(), time.thread_time(), time.process_time()), began, strict=True))
            line = {"subject": subject, "ended": ended, "wall": wall, "own_cpu": own, "process_cpu": all_of_it, "load": os.getloadavg()[0]}
            if wall > 20:
                line["before"] = others()
                frames = sys._current_frames()
                line["after"] = others()
            with open("/tmp/lane-reads.jsonl", "a") as out:
                print(json.dumps(line), file=out)

    def _timed_rows(
'''
path.write_text(text.replace(old, timed))
PY
python -c 'import evermatter.writer_lease as lease; print("THE ALLOWANCE", lease._FOREGROUND_CLAIM_READ_SECONDS, lease.__file__)'
rep() { local began=$(date +%s) rc; one --basetemp=$T/rep-$1 native/test_save_route.py -k 'costs_the_caller_only_time and lost' > $T/rep-$1.txt 2>&1; rc=$?; echo "REPEAT $1: exit $rc, $(($(date +%s) - began)) s: $(grep -aE "[0-9]+ (passed|failed)" $T/rep-$1.txt | tail -1 | cut -c1-90)"; grep -aE "^FAILED|^ERROR|^CUT" $T/rep-$1.txt | cut -c1-420 | head -3; return $rc; }
export -f rep
reads() { python - "$1" <<'PY'
import json, statistics, sys
from collections import defaultdict
from pathlib import Path
path, found = Path("/tmp/lane-reads.jsonl"), defaultdict(list)
for line in path.read_text().splitlines() if path.exists() else ():
    found[(line := json.loads(line))["subject"]].append(line)
for subject, lines in sorted(found.items()):
    walls = sorted(line["wall"] for line in lines)
    print(f"READS {sys.argv[1]}, {subject}: {len(walls)}, median {statistics.median(walls)}, 95th {walls[int(0.95 * (len(walls) - 1))]}, "
          f"slowest {walls[-3:]} ms, over 50 ms {sum(wall >= 50 for wall in walls)}, TimeoutError {sum(line['ended'] == 'TimeoutError' for line in lines)}")
slow = sorted((line for lines in found.values() for line in lines if line["wall"] > 20), key=lambda line: -line["wall"])
for line in slow[:8]:
    print("SLOW", json.dumps(line)[:700])
path.rename(f"/tmp/lane-reads-{sys.argv[1]}.jsonl") if path.exists() else None
PY
}
for n in 1 2 3 4 5 6 7 8 9 10; do rep alone-$n || RED="$RED alone-$n"; done > $T/alone.txt 2>&1
alone=$?; cat $T/alone.txt; reads alone
printf 'beside-%s\n' 1 2 3 4 5 6 7 8 9 10 11 12 | xargs -P 6 -I {} bash -c 'rep {}' > $T/beside.txt 2>&1 || RED="$RED beside"
cat $T/beside.txt; reads beside
echo "RECAP: alone $(grep -c 'exit 0' $T/alone.txt) of 10 passed, six at a time $(grep -c 'exit 0' $T/beside.txt) of 12 passed"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the lost core"
