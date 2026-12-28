set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
from=$SECONDS
timeout 5700 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=300 -p no:cacheprovider $(grep -rlE "query_compat|query_data|timeline_query|\"lte\"|date_to" tests/test_*.py) > /tmp/part.txt 2>&1; rc=$?
echo "== python: exit $rc after $((SECONDS - from)) s"
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/part.txt | cut -c1-500 | tail -40
[ $rc = 0 ] || tail -120 /tmp/part.txt | cut -c1-700
exit $rc
