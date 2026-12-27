cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
python -m pytest -v -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_service_manager.py tests/test_vault_store_default_migration.py tests/test_unattended_install.py tests/test_unattended_recovery.py tests/test_service_upgrade.py tests/test_managed_install_rehearsal.py tests/test_standby_promotion.py tests/test_scaffold_no_leak.py $(grep -vE '^#|^$' tests/pr_guard_modules.txt | tr '\n' ' ') > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -60; exit $R
