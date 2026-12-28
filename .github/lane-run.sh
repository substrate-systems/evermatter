set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
echo "== CONTROL on main"; timeout 1500 python -m pytest -v -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider tests/test_write_intake_page_identity.py tests/test_vault_store_served.py -k "behind_a_replace or as_the_saves_ahead or outside_the_reference_scan or reads_its_name_at_the_replay or chain_of_queued or copy_with_the_same_id or two_queued_edits or same_page_after_a_move or was_creating or behind_a_direct_create or after_a_give_up or two_pages_hold or same_title_is_refused or never_replaces_a_second or after_another_page_takes" > /tmp/t.txt 2>&1; b=$?
grep -E "PASSED|FAILED|ERROR|passed|failed" /tmp/t.txt | cut -c1-300 | tail -90; tail -200 /tmp/t.txt | cut -c1-260
exit $b
