# Why does the store refuse an opening in the comparison of twins? The reason goes into a file of its own.
export CARGO_TARGET_DIR="$PWD/native/read-engine/target" M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --release --locked --manifest-path $M > $T/build.txt 2>&1 || { grep -aE -A14 "^error" $T/build.txt | head -60; echo "RED: NO ENGINE"; exit 1; }
echo "THE ENGINE BUILDS, at ${SECONDS} s"
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/release/evermatter-read
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; exit 1; }
export LD_PRELOAD OPENING_NOTES=$T/opening.txt
export TMPDIR=$(mktemp -d /tmp/wc.XXXX)
cat >> src/evermatter/save_rebuild.py <<'PY'


_asked_for = admit


def _where(notes, after):
    import sys
    import threading
    import traceback

    names = {thread.ident: thread.name for thread in threading.enumerate()}
    said = [f"-- {after} s after the request began\n"]
    for ident, frame in sys._current_frames().items():
        lines = [f"{part.filename.rpartition('/')[2]}:{part.lineno} {part.name}" for part in traceback.extract_stack(frame)]
        if "threading.py" in lines[-1] and len(lines) < 5 or ident == threading.get_ident():
            continue
        said.append(f"   {names.get(ident)}: " + " < ".join(reversed(lines[-14:])) + "\n")
    with open(notes, "a", encoding="utf-8") as file:
        file.writelines(said)


def admit(root, command, epoch):
    import os
    import threading

    notes, began = os.environ["OPENING_NOTES"], time.monotonic()
    timers = [threading.Timer(after, _where, (notes, after)) for after in (0.2, 5.0)]
    for timer in timers:
        timer.start()
    found = _asked_for(root, command, epoch)
    for timer in timers:
        timer.cancel()
    with open(notes, "a", encoding="utf-8") as file:
        file.write(f"{command} opened={found} took={time.monotonic() - began:.3f}\n")
    return found
PY
sed -i 's/^_OPEN_WAIT_SECONDS = 0.25$/_OPEN_WAIT_SECONDS = 12.0/' src/evermatter/save_rebuild.py
timeout 900 python -m pytest -p conftest -q --tb=line --timeout=800 "native/test_save_manifest_claims.py" -k "oars" > $T/one.txt 2>&1; echo "== exit $?, at ${SECONDS} s"; tail -4 $T/one.txt | cut -c1-300; head -40 $T/opening.txt | cut -c1-1800
echo "END"
