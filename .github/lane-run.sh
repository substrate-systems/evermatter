set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
run(){ echo "== $1"; shift; timeout 2400 python -m pytest -q -rfEp --tb=short -p no:cacheprovider "$@" > /tmp/t.txt 2>&1; echo "exit $?"
grep -E "^(PASSED|FAILED|ERROR)|passed|failed|^E  " /tmp/t.txt | cut -c1-420 | tail -120; }
run RENAME -n 4 -o timeout=300 tests/test_write_intake_page_identity.py -k "takes_the_name or spent_its_call_time"
run KILLS -n 4 -o timeout=300 tests/test_vault_store_save_kills.py -k "test_repeat_save"
exit 0
