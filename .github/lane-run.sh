set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
echo "== TESTS"; timeout 1800 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider tests/test_entity_evidence.py tests/test_vault_store_corpus_scans.py tests/test_entity_lifecycle_surface.py $(ls tests/test_entity_recurrence*.py tests/test_attention*.py tests/test_audit*.py) > /tmp/t.txt 2>&1; b=$?
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -40; [ $b = 0 ] || tail -200 /tmp/t.txt | cut -c1-400
echo "== NEW"; timeout 2400 python -m pytest -q -s --tb=short -o timeout=2300 -p no:cacheprovider tests/test_zz_listing.py 2>&1 | cut -c1-240 | tail -900; a=${PIPESTATUS[0]}
[ $a = 0 ] && [ $b = 0 ]
