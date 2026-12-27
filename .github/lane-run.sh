cd "$W"
git fetch -q --unshallow origin 2>/dev/null || true
export PYTHONPATH=src:tests PYTHONDONTWRITEBYTECODE=1
env -u T -u W python -m pytest -q -p no:cacheprovider -n 4 --dist worksteal --timeout=900 --tb=short -rf tests/test_reading_modes_are_named.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_vault_store_visibility_parity.py tests/test_vault_store_served.py tests/test_vault_store_read_surface.py tests/test_access_doors.py tests/test_closed_folders_in_replies.py tests/test_upload_block.py tests/test_one_step_upload.py tests/test_profile_write_guard.py tests/test_hook_tool_result.py tests/test_tool_schema_budget.py 2>&1 | grep -aE '^E  |^FAILED|^ERROR| passed| failed' | cut -c1-500 | tail -60
exit ${PIPESTATUS[0]}
