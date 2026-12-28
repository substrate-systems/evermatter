export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_READ_ENGINE_DEBUG_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# The Python of a service, as in ci.yml.
export UV_PYTHON=3.13
# As ci.yml does it: the vector comparison builds its small encoders with onnx, at the version that the lock names.
{ uv sync --frozen --extra embeddings-onnx && uv export --frozen --extra embeddings --no-hashes --no-emit-project > $T/locked.txt \
  && uv pip install onnx --constraints $T/locked.txt; } > $T/sync.txt 2>&1 || { tail -30 $T/sync.txt; echo "RED: NO ONNX, THE RUN ENDS HERE"; exit 1; }
# The whole text of a red step stays in the log, which is sealed.
step() { local name=$1; shift; "$@" > $T/$name.txt 2>&1; local code=$?; echo "$name exit $code, at $SECONDS s"
  grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$name.txt | cut -c1-400 | sort -u | head -60
  [ $code = 0 ] || { RED="$RED $name"; echo "---- $name"; tail -500 $T/$name.txt | cut -c1-700; echo "---- end of $name"; }; }
tested() { TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=1500 --tb=short -rfs "$@"; }
native() { tested -p conftest "$@"; }
if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then grep -aE -A25 "^(error|warning)" $T/build.txt | head -500; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; fi
echo "built at $SECONDS s"
python --version
step lint bash native/lint.sh
step crate cargo test --locked --manifest-path $M
step ruff ruff check . --select F
step style ruff check benchmarks/read_conformance/engine.py native/test_folded_names_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_query_records_parity.py native/test_read_door_search.py native/test_read_door_service.py native/test_read_page_parity.py native/test_read_units_parity.py native/test_search_hunt.py native/test_search_parity.py native/test_vector_search_parity.py src/evermatter/face_groups.py src/evermatter/read_door.py src/evermatter/read_door_ingress.py src/evermatter/read_door_process.py src/evermatter/read_door_records.py src/evermatter/read_door_search.py src/evermatter/read_door_serve.py src/evermatter/read_engine_client.py src/evermatter/read_engine_search_state.py tests/test_face_operations.py tests/test_read_door_on.py tests/test_read_door_search.py tests/test_read_door_serve.py 
# The three jobs of ci.yml, one after the other.
part() { TMPDIR=/tmp/ct python native/run_tests.py "$1"; }
step pages part "pages and searches"
step recalls part recalls
step served part doors
B=benchmarks/read_conformance/baseline.json
step board env PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B
tail -30 $T/board.txt | cut -c1-300; diff $B $T/new.json || RED="$RED baseline"
step doors tested tests/test_read_door_*.py tests/test_read_engine_*.py tests/test_face_operations.py tests/test_ci_reliability_contract.py -n 4
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"
