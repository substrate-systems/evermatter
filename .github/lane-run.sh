cd "$W"; export PYTHONPATH=src
python -V
python -m pytest -q -p no:cacheprovider -n 4 --timeout 1800 tests/test_vault_store_readers.py tests/test_tool_schema_budget.py tests/test_preferred_command_names.py tests/test_vault_store_removal.py tests/test_vault_store_removal_doors.py tests/test_vault_store_removal_replicas.py tests/test_vault_store_removal_waiting.py tests/test_vault_store_removal_work.py > $T/new.txt 2>&1; echo "branch exit $?"
grep -E '^E  |^FAILED|^ERROR|passed|failed' $T/new.txt | cut -c1-230 | tail -40
K='test_a_placement_that_cannot_be_read_leaves_out_one_name_only'
git fetch -q --depth 1 origin main && git worktree add -q $T/main FETCH_HEAD
( cd $T/main && python -m pytest -q -p no:cacheprovider --timeout 900 tests/test_sensitivity_lineage_pages_without_graph_rows.py -k "$K" 2>&1 | tail -4 | cut -c1-230 ); echo "main on 3.14 above"
( export UV_PROJECT_ENVIRONMENT=$T/v313; unset VIRTUAL_ENV; uv run --frozen --python 3.13 python -m pytest -q -p no:cacheprovider --timeout 900 tests/test_sensitivity_lineage_pages_without_graph_rows.py -k "$K" 2>&1 | tail -4 | cut -c1-230 ); echo "branch on 3.13 above"
