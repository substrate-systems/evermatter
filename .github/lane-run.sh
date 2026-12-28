export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
grep -aE -A8 "^warning" $T/build.txt | head -40
said() { echo "$1 exit $2, at $SECONDS s"; grep -qaE " passed| failed|^test result" $T/$1.txt || tail -8 $T/$1.txt | cut -c1-300; grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result|reads of [0-9]+ vaults" $T/$1.txt | cut -c1-600 | head -60; grep -aE "^E  |panicked" $T/$1.txt | cut -c1-900 | head -80; }
native() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=1500 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; [ $code = 0 ] || RED="$RED $name"; }
group() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=600 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; [ $code = 0 ] || RED="$RED $name"; }
ruff check $(git diff --name-only --diff-filter=d HEAD^ | grep '\.py$') || RED="$RED ruff"
bash native/lint.sh > $T/lint.txt 2>&1; code=$?; echo "lint.sh exit $code"; grep -aE -A8 "^error" $T/lint.txt | cut -c1-240 | head -90; [ $code = 0 ] || RED="$RED lint"
cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; code=$?; said crate $code; [ $code = 0 ] || RED="$RED crate"
native reads native/test_read_page_parity.py native/test_cited_by_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_read_units_parity.py
native beside native/test_query_records_parity.py native/test_search_parity.py native/test_search_hunt.py
native door native/test_read_door_service.py native/test_read_door_search.py
group doors tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_read_door_on.py tests/test_read_door_shadow.py
group guards $(grep -v '^#' tests/pr_guard_modules.txt)
hunt() { EVERMATTER_PAGE_HUNT="$2" TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q -s --timeout=3000 --tb=short -rfs native/test_read_page_hunt.py > $T/$1.txt 2>&1; }
hunt hunt-a "20270104 900" & a=$!
hunt hunt-b "28122026 900" & b=$!
wait $a; code=$?; said hunt-a $code; [ $code = 0 ] || RED="$RED hunt-a"
wait $b; code=$?; said hunt-b $code; [ $code = 0 ] || RED="$RED hunt-b"
B=benchmarks/read_conformance/baseline.json
PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B > $T/old-board.txt 2>&1; echo "written anew, against the committed baseline exit $?, at $SECONDS s"; grep -aE "baseline|differ" $T/old-board.txt | cut -c1-300 | tail -20
diff $B $T/new.json && echo "THE COMMITTED BASELINE IS THE ONE THIS RUN WRITES"
cp $T/new.json $B
echo "BASELINE $(sha256sum $B)"
PYTHONPATH=benchmarks python -m read_conformance --compare $B > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; grep -aE "matched|differ|baseline" $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
native conformance tests/test_read_conformance.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_reading_modes_are_named.py
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"
