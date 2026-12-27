export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
unshare -Urm true && echo 'user namespaces: yes' || echo 'user namespaces: NO'
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
# Clippy judges the files that this change touches; the ones before it have their own findings.
own() { printf '%s\n' src/backlinks.rs src/json.rs src/main.rs src/protocol.rs src/read.rs src/recall/mod.rs src/records.rs src/records/statement.rs src/sandbox.rs src/search/browse.rs src/search/filters.rs src/search/mod.rs src/search/query.rs src/shown.rs  > $T/own.txt; test -s $T/own.txt && grep -aF -f $T/own.txt $1; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
python - <<'P'
import re
path = "native/test_query_records_parity.py"
text = open(path).read()
old = "                assert not read.done(), read.result().reason\n"
new = ("                told = read.result() if read.done() else None\n"
       "                now = asyncio.get_running_loop().time()\n"
       "                began = locals().get('began', now); looked = locals().get('looked', 0) + 1\n"
       "                seen = locals().get('seen', set())\n"
       "                threads = list(Path(f'/proc/{process.pid}/task').iterdir())\n"
       "                seen |= {(str(c), json.dumps(_limits(c))) for c in children(process.pid)}\n"
       "                files = [(t / 'children').exists() for t in threads]\n"
       "                assert told is None, ('PROBE', round(now - began, 3), looked, told.reason, told.timings, files, sorted(seen)[:4])\n")
assert text.count(old) == 1
open(path, "w").write(text.replace(old, new))
P
TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=300 --tb=short native/test_query_records_parity.py -k "ends_with_its_read" > $T/one.txt 2>&1; echo "exit $?"
grep -aE "PROBE|^E  |passed|failed|error" $T/one.txt | cut -c1-1800 | head -20
cat /proc/$$/task/$$/children > /dev/null && echo "children file: yes" || echo "children file: NO"
echo "PROBE DONE"
