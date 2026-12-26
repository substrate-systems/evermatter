set -x
rc=0
python -m pytest -q -n 4 --timeout=900 -rf --tb=short -p no:cacheprovider $(git ls-files 'tests/test_vault_store_kept_admission.py' 'tests/test_vault_store_rederive*.py' 'tests/test_vault_store_admission*.py' 'tests/test_sensitivity*.py' 'tests/test_scope_pass*.py' 'tests/test_collection_store_governance*.py' 'tests/test_collection_store_history*.py' 'tests/test_governance*.py' 'tests/test_vault_store_migration*.py' 'tests/test_vault_store_verify*.py' 'tests/test_relayout*.py' 'tests/test_parser_pass_serving.py' 'tests/test_alias_portability*.py' 'tests/test_scaffold_no_leak.py') || rc=1
exit $rc
