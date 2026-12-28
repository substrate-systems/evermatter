set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
echo "== TESTS"; timeout 1800 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=300 -p no:cacheprovider $(ls tests/test_dreamer_*.py tests/test_upkeep_*.py tests/test_sensed_*.py tests/test_relation_sensor_*.py) > /tmp/t.txt 2>&1; b=$?
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -250 /tmp/t.txt | cut -c1-400
[ $b = 0 ]
