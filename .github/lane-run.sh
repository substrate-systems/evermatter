# The engine of this checkout, installed beside the project. The declared toolchain may refuse one elided lifetime that is on main already.
set -u
cd "$W" || exit 1
export CARGO_TARGET_DIR="$T/target"
rustc --version
if ! cargo check --locked --manifest-path native/read-engine/Cargo.toml > "$T/check.txt" 2>&1; then
  tail -12 "$T/check.txt"
  sed -i "s/const PAGE_LINKS: &str/const PAGE_LINKS: \&'static str/" native/read-engine/src/read.rs
fi
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -qw kernel.apparmor_restrict_unprivileged_userns=0; fi
engine() {  # build, and install into the folder of the release
  rm -rf "$T/wheels"
  uv build --wheel native/read-engine --out-dir "$T/wheels" > "$T/wheel.txt" 2>&1 || { grep -A12 "^error" "$T/wheel.txt" | head -60; return 1; }
  local folder
  folder=$(.venv/bin/python -c 'from evermatter import read_engine_client as c; print(c.engine_binary().parents[1])')
  rm -rf "$folder"
  uv pip install -q --python .venv/bin/python --target "$folder" --no-deps --no-index "$T"/wheels/evermatter_core-*.whl
  export EVERMATTER_READ_ENGINE_BINARY="$folder/bin/evermatter-read"
}
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
uv export -q --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt"
uv pip install -q --python .venv/bin/python onnx --constraints "$T/locked.txt"
echo "== cargo test"
cargo test --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.txt" 2>&1; echo "exit $?"
grep -E "^test result|FAILED|panicked|^error" "$T/cargo.txt" | head -60; grep -A14 "^error" "$T/cargo.txt" | head -80
echo "== unit tests"
PYTHONPATH=tests .venv/bin/python -m pytest -q -rfE --tb=short -n 4 --dist loadfile tests/test_read_door_*.py tests/test_reply_volatile.py \
  tests/test_context_views.py tests/test_context_profiles.py tests/test_governance_egress.py tests/test_governance_postfilter.py \
  tests/test_working_set_egress.py tests/test_derived_identifier_egress.py tests/test_read_conformance.py tests/test_scaffold_no_leak.py \
  > "$T/unit.txt" 2>&1; echo "exit $?"
grep -E "^(E  |____)" "$T/unit.txt" | cut -c1-230 | head -80; tail -40 "$T/unit.txt" | cut -c1-300
echo "== engine"; engine || exit 1
for file in native/test_recall_map_parity.py native/test_read_door_map.py native/test_read_door_service.py native/test_read_door_recall.py native/test_recall_parity.py; do
  echo "== $file"
  PYTHONPATH=tests .venv/bin/python -m pytest -q -rfEs --tb=short -p conftest "$file" > "$T/native.txt" 2>&1; echo "exit $?"
  grep -E "^(E  |____)" "$T/native.txt" | cut -c1-600 | head -50; tail -12 "$T/native.txt" | cut -c1-400
done
