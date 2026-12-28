set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
echo "== NEW"; timeout 2400 python -m pytest -q -s --tb=short -o timeout=2300 -p no:cacheprovider tests/test_zz_pace.py 2>&1 | cut -c1-240 | tail -420; a=${PIPESTATUS[0]}
echo "== TESTS"; timeout 1800 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=300 -p no:cacheprovider $(ls tests/test_dreamer_*.py tests/test_upkeep_*.py tests/test_sensed_*.py tests/test_relation_sensor_*.py) > /tmp/t.txt 2>&1; b=$?
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -150 /tmp/t.txt | cut -c1-400
git fetch -q --depth 1 https://github.com/substrate-systems/evermatter.git bcc99609d6336a334d86698f54144c15389728ee 2>&1 || git fetch -q --depth 1 https://github.com/substrate-systems/evermatter.git main; git checkout -q FETCH_HEAD -- src
echo "== MAIN"; PACE_PROFILE=0 timeout 2400 python -m pytest -q -s --tb=short -o timeout=2300 -p no:cacheprovider tests/test_zz_pace.py 2>&1 | cut -c1-240 | tail -60
[ $a = 0 ] && [ $b = 0 ]
