# The two test files of the read door that were red in the run before.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
timeout 600 "$PY" -m pytest -q -rfE --tb=short -n 4 -o timeout=180 tests/test_read_door_serve.py tests/test_read_door_recall.py > /tmp/part.txt 2>&1
code=$?
echo "exit $code"
grep -E "^(FAILED|ERROR) |(passed|failed).* in " /tmp/part.txt | cut -c1-300
grep -E "^(_{3,} .* _{3,}|E  |tests/|src/)" /tmp/part.txt | cut -c1-300 | head -60
exit $code
