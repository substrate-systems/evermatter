echo "== the removal's own modules"
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile --durations=8 \
  tests/test_source_removal.py tests/test_source_removal_stays.py tests/test_vault_store_removal.py \
  tests/test_vault_store_removal_doors.py tests/test_vault_store_removal_replicas.py \
  tests/test_vault_store_removal_waiting.py tests/test_vault_store_removal_work.py tests/test_removal_places.py \
  tests/test_store_service_captures.py tests/test_service_transition_receipt.py || rc=1
echo "== the modules around it"
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile \
  tests/test_vault_store_importer.py tests/test_vault_store_migration.py tests/test_vault_store_projector.py \
  tests/test_vault_store_held.py tests/test_vault_store_guard.py tests/test_vault_store_relationships.py \
  tests/test_vault_store_rederive.py tests/test_access.py tests/test_access_doors.py tests/test_access_entry_places.py \
  tests/test_access_read_paths.py tests/test_vault_backup.py tests/test_client_artifacts.py \
  tests/test_every_reading_mode_and_a_closed_folder.py tests/test_link_acquisition_media_text_store.py \
  tests/test_import_filing.py tests/test_source_result_attribution.py tests/test_import_yields_to_interactive_writes.py $(ls tests/test_adoption_*.py) || rc=1
echo "== guards"
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile $(grep '^tests/' tests/pr_guard_modules.txt) || rc=1
