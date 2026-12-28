set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
echo "== 0. the engine, and the packages of the vector comparison as ci.yml installs them"
if ! cargo build --locked --manifest-path $M > "$T/build.txt" 2>&1; then
  grep -E -A14 "^error" "$T/build.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
E="$W/native/read-engine/target"
[ -x "$E/release/evermatter-read" ] && [ -x "$E/debug/evermatter-read" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$E/release/evermatter-read" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$E/debug/evermatter-read"
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2> /dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"; echo "onnx exit $?"
said() {  # FILE: the counts, each red or skipped test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR|SKIPPED) " "$1" | cut -c1-300
  grep -E "^(E  |_____)" "$1" | cut -c1-900 | head -150
}
echo "== 1. the comparisons that the first run left out or skipped"
PYTHONPATH="$W/src:$W/tests" timeout 1200 "$PY" -m pytest -q -rfEs --tb=short -p conftest -n auto --dist worksteal native/test_vector_search_parity.py native/test_read_units_parity.py > "$T/vector.txt" 2>&1; echo "exit $?"
said "$T/vector.txt"
for part in recalls doors; do
  echo "== 2. $part, as ci.yml runs them"
  timeout 2100 "$PY" native/run_tests.py "$part" > "$T/$part.txt" 2>&1; echo "exit $?"
  said "$T/$part.txt"
done
echo "== end"
