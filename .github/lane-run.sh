set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
stage() { echo "== $(date +%H:%M:%S) $*"; }

stage "the engine"
cargo build --locked --manifest-path $M 2>&1 | tail -1
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "pages and searches, as CI runs them, the neighbourhood among them"
timeout 2400 "$PY" native/run_tests.py "pages and searches" > "$T/ps.txt" 2>&1; code=$?
echo "pages and searches: exit $code"
grep -E "^(FAILED|ERROR|SKIPPED) |[0-9]+ (passed|failed)" "$T/ps.txt" | cut -c1-260 | head -40
grep -E "^(E  |_____)" "$T/ps.txt" | cut -c1-600 | head -40
stage "the neighbourhood alone"
timeout 900 "$PY" -m pytest -q -rfEs --tb=short -n 4 -p conftest native/test_graph_context_parity.py > "$T/graph.txt" 2>&1; alone=$?
echo "graph: exit $alone"
grep -E "^(FAILED|ERROR|SKIPPED) |[0-9]+ (passed|failed)" "$T/graph.txt" | cut -c1-260 | head -40
stage "end after $SECONDS s"
[ "$code$alone" = 00 ]
