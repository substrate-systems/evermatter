set -o pipefail
cd "$W"
python -m pytest -q -n 4 --tb=line -rfE -p no:cacheprovider --timeout 300 tests/test_collection_store_edit_back.py tests/test_first_plan_list.py tests/test_vault_store_default_migration.py tests/test_agenda.py 2>&1 | grep -E "^(FAILED|ERROR|E  )|passed|failed" | cut -c1-400
