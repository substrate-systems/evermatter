set -u
cd "$W" || exit 1
t(){ timeout 1500 python -m pytest -q -rfE --tb=short -p no:cacheprovider -n 4 "$@" 2>&1 | tail -45 | cut -c1-400; }
echo "== new source"
t tests/test_semantic_units.py tests/test_semantic_unit_read.py tests/test_vault_store_relationships.py tests/test_observe_memory.py tests/test_semantic_blocks*.py tests/test_markdown_relations*.py tests/test_working_set*.py tests/test_vocabulary*.py tests/test_scaffold_no_leak.py $(grep -vE '^\s*(#|$)' tests/pr_guard_modules.txt | tr '\n' ' ')
python -m ruff check src tests 2>&1 | tail -5
echo "== the comparison test on main's source"
git fetch -q --depth 1 origin main && git checkout -q FETCH_HEAD -- src/evermatter/semantic_units.py src/evermatter/semantic_blocks.py src/evermatter/markdown_relations.py && t tests/test_semantic_units.py
exit 0
