export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# The whole text of a red step stays in the log, which is sealed.
step() { local name=$1; shift; "$@" > $T/$name.txt 2>&1; local code=$?; echo "$name exit $code, at $SECONDS s"
  grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$name.txt | cut -c1-400 | sort -u | head -60
  [ $code = 0 ] || { RED="$RED $name"; echo "---- $name"; tail -700 $T/$name.txt | cut -c1-700; echo "---- end of $name"; }; }
tested() { TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=1500 --tb=short -rfs "$@"; }
native() { tested -p conftest "$@"; }
if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then grep -aE -A25 "^(error|warning)" $T/build.txt | head -500; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; fi
echo "built at $SECONDS s"; grep -aE -A8 "^warning" $T/build.txt | head -60
step crate cargo test --locked --manifest-path $M
step ruff ruff check . --select F
step search native native/test_search_parity.py -n 4
step hunt native native/test_search_hunt.py -n 4
step door native native/test_read_door_search.py -n 4
step faces tested tests/test_face_operations.py -n 4
step on tested tests/test_read_door_on.py -n 4
B=benchmarks/read_conformance/baseline.json
step board env PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B
tail -30 $T/board.txt | cut -c1-300; diff $B $T/new.json || RED="$RED baseline"
# Beside the list: what else shares the changed files.
step names native native/test_folded_names_parity.py native/test_vector_search_parity.py native/test_read_units_parity.py -n 4
step doors tested tests/test_read_door_search.py tests/test_read_door_serve.py tests/test_read_door_shadow.py -n 4
step style ruff check native/test_folded_names_parity.py native/test_read_door_search.py native/test_search_hunt.py native/test_search_parity.py src/evermatter/face_groups.py src/evermatter/read_door.py src/evermatter/read_door_ingress.py src/evermatter/read_door_process.py src/evermatter/read_door_search.py src/evermatter/read_door_serve.py src/evermatter/read_engine_search_state.py tests/test_face_operations.py tests/test_read_door_on.py tests/test_read_door_search.py 
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"
