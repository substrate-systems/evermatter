set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
echo "== TESTS"; timeout 3300 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider $(ls tests/test_write_intake*.py tests/test_vault_store_served.py tests/test_operation_entries*.py tests/test_page_name*.py tests/test_supersede*.py tests/test_replace*.py tests/test_title*.py tests/test_read_page*.py tests/test_lifecycle*.py tests/test_get_page*.py tests/test_page_id*.py tests/test_custody*.py tests/test_write_no_loss*.py tests/test_save_custody*.py tests/test_semantic_contract*.py tests/test_module_*.py tests/test_batch_payload*.py tests/test_capture_attempts*.py tests/test_source_native_custody.py 2>/dev/null) > /tmp/t.txt 2>&1; b=$?
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400 | tail -60; [ $b = 0 ] || tail -400 /tmp/t.txt | cut -c1-300
exit $b
