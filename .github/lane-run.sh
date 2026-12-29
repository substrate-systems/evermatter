set -u
cd "$W" || exit 1
b=0
T="tests/test_kept_save_answers.py"
echo "== new source"
timeout 900 python -m pytest -q -rfE --tb=long -n 3 -o timeout=600 -p no:cacheprovider $T > /tmp/a.txt 2>&1 || b=1
tail -120 /tmp/a.txt | cut -c1-400
echo "== the same tests on main's source"
git fetch -q --depth 1 origin de05d919416c0f3045eee469026e207dd7f0af6f && cp -r src /tmp/newsrc && git checkout -q de05d919416c0f3045eee469026e207dd7f0af6f -- src && { timeout 900 python -m pytest -q -rfE --tb=short -n 3 -o timeout=600 -p no:cacheprovider $T > /tmp/o.txt 2>&1; grep -E "^(FAILED|ERROR|E  )|passed|failed" /tmp/o.txt | cut -c1-500; }
rm -rf src && cp -r /tmp/newsrc src
echo "== neighbours"
timeout 3000 python -m pytest -q -rfE --tb=short -n 4 -o timeout=600 -p no:cacheprovider $(ls tests/test_write_intake*.py tests/test_vault_store_redeem.py tests/test_cloud_kept_save.py tests/test_collection_store_service.py tests/test_collection_store_governance.py tests/test_command_surface_typed_refusals.py tests/test_agent_refusal*.py tests/test_*refresh*.py tests/test_governance_receipts.py tests/test_read_door*.py tests/test_save_answer*.py 2>/dev/null) > /tmp/t.txt 2>&1 || b=1
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400
exit $b
