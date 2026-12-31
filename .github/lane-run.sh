set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
r(){ timeout 1900 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider "$@" > /tmp/t.txt 2>&1; b=$?; grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -120 /tmp/t.txt | cut -c1-300; echo "PART $b"; }
t=0
r tests/test_native_*.py tests/test_serving_vault.py tests/test_media_allowance_projection.py; t=$((t|b))
r tests/test_records_*.py tests/test_record_query_budget.py tests/test_source_native*.py; t=$((t|b))
r tests/test_edit*.py tests/test_agent_tool_surface.py tests/test_user_notes.py; t=$((t|b))
echo "PARTS $t"; exit $t
