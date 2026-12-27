export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
grep -aE -A8 "^warning" $T/build.txt | head -40
said() { echo "$1 exit $2, at $SECONDS s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|panicked| passed| failed|^test result" $T/$1.txt | cut -c1-600 | head -45; }
native() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=1500 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; return $code; }
ruff check $(git diff --name-only HEAD^ -- '*.py') || RED="$RED ruff"
cargo clippy --locked --manifest-path $M --all-targets -- -D warnings > $T/clippy.txt 2>&1 || { grep -aE -A8 "^(error|warning)" $T/clippy.txt | head -40; RED="$RED clippy"; }
cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; code=$?; said crate $code; [ $code = 0 ] || { grep -aE -A14 "^---- |panicked at" $T/crate.txt | head -60; RED="$RED crate"; }
native search native/test_search_parity.py native/test_vector_search_parity.py native/test_search_hunt.py native/test_folded_names_parity.py || RED="$RED search"
native reads native/test_query_records_parity.py native/test_read_page_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_title_parity.py native/test_cited_by_parity.py native/test_read_units_parity.py native/test_review_*.py native/test_recheck_*.py || RED="$RED reads"
native door native/test_read_door_service.py native/test_read_door_search.py native/test_read_door_recall.py native/test_read_engine_store_swap.py tests/test_read_conformance.py || RED="$RED door"
PYTHONPATH=benchmarks python -m read_conformance --compare benchmarks/read_conformance/baseline.json > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; tail -30 $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: read coverage"
