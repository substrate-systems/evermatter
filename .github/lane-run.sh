set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
export PYTHONPATH="$W/src:$W/tests"
stage() { echo "== $(date +%H:%M:%S) $*"; }
stage "the engine"
cargo build --release --locked --manifest-path $M > "$T/build.txt" 2>&1 || { grep -E -A14 "^error" "$T/build.txt" | cut -c1-240 | head -80; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
stage "the trial"
timeout 2700 "$PY" -m pytest -s -q -rfE --tb=short -p conftest native/trial_what_rests_on_a_page.py > "$T/trial.txt" 2>&1; code=$?
grep -aoE "TRIAL .*" "$T/trial.txt" | cut -c1-900
grep -E "^(FAILED|ERROR) |^E  |[0-9]+ (passed|failed)" "$T/trial.txt" | cut -c1-900 | head -40
stage "end after $SECONDS s; trial: exit $code"
exit $code
