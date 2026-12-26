set -eu
cd "$W"
set -- tests/test_cell_compare_effects.py tests/test_cell_read_comparison.py tests/test_cell_read_night.py tests/test_cell_comparison_health.py
git diff HEAD^ HEAD -- src/evermatter native/read-engine infra/cellctl > "$T/implementation.patch"
git apply -R "$T/implementation.patch"
set +e
python -m pytest -q "$@" > "$T/red.log" 2>&1
rc=$?
set -e
tail -42 "$T/red.log"
git apply "$T/implementation.patch"
test "$rc" = 1
grep -q 'the worker has no private read scope' "$T/red.log"
grep -q 'cell_read_comparison' "$T/red.log"
grep -q 'cell_read_night' "$T/red.log"
grep -q 'discard_read_comparison_state' "$T/red.log"
python -m pytest -q "$@"
cargo test --locked --manifest-path native/read-engine/Cargo.toml frame::tests
cargo test --locked --manifest-path native/read-engine/Cargo.toml store::tests
python scripts/validate-public-artifacts.py --repository
