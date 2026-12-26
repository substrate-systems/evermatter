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


def admit(root, command, epoch):
    import os
    import traceback

    from . import due_state_queue
    from .collection_store import runtime

    began, server, said = time.monotonic(), runtime._server(root), []
    log.info = lambda text, *named: said.append((text % named, traceback.format_exc()))
    found = _asked_for(root, command, epoch)
    with open(os.environ["OPENING_NOTES"], "a", encoding="utf-8") as notes:
        notes.write(f"{command} opened={found} wait={_OPEN_WAIT_SECONDS} took={time.monotonic() - began:.3f} "
                    f"server={server is not None} runtime={getattr(server, 'runtime', None) is not None} "
                    f"queue={due_state_queue.serves(root)} epoch={epoch!r} now={activation(root, command)!r}\n")
        for text, trace in said:
            notes.write(f"   {text}\n{trace}\n")
    return found
PY
look() { timeout 900 python -m pytest -p conftest -q --tb=line --timeout=800 "native/test_save_manifest_claims.py" > $T/$1.txt 2>&1; echo "== $1: exit $?, at ${SECONDS} s"; tail -4 $T/$1.txt | cut -c1-300; head -60 $T/opening.txt | cut -c1-300; echo "openings: $(grep -c opened=True $T/opening.txt) made, $(grep -c opened=False $T/opening.txt) refused"; rm -f $T/opening.txt; }
look as-it-is
sed -i 's/^_OPEN_WAIT_SECONDS = 0.25$/_OPEN_WAIT_SECONDS = 20.0/' src/evermatter/save_rebuild.py; grep -n "^_OPEN_WAIT_SECONDS" src/evermatter/save_rebuild.py
look longer-wait
echo "END"
