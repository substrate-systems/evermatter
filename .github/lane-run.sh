cd "$W"
export CARGO_TARGET_DIR="$PWD/native/read-engine/target" RED=; M=native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { tail -30 $T/build.txt; echo "NO ENGINE"; exit 1; }
PYTHONPATH=benchmarks python -m read_conformance --compare benchmarks/read_conformance/baseline.json > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; tail -30 $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
part() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=1500 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; echo "$name exit $code, at $SECONDS s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED| passed| failed" $T/$name.txt | cut -c1-500 | head -40; [ $code = 0 ] || RED="$RED $name"; }
part recall native/test_recall_*parity.py native/test_recall_behind.py native/test_recall_hunt.py native/test_recall_day_hunt.py
part reads native/test_query_records_parity.py native/test_read_page_parity.py native/test_title_parity.py native/test_read_units_parity.py native/test_page_roles_parity.py
part door native/test_read_door_service.py native/test_read_door_search.py native/test_read_door_recall.py tests/test_read_conformance.py
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"
