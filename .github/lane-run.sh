cd "$W"; export PYTHONPATH=src
# 1. This lane, lanes A and B, and the tests that list every tool or command.
MINE="tests/test_public_pages.py tests/test_public_page_reads.py tests/test_public_page_reads_script.py tests/test_public_page_text.py tests/test_page_read_spending.py tests/test_supplier_transport.py tests/test_supplier_credit_ledger.py"
NEAR="tests/test_video_research.py tests/test_link_save.py tests/test_link_acquisition.py tests/test_link_acquisition_cloud.py tests/test_link_acquisition_media_text.py tests/test_preferred_command_names.py tests/test_cloud_cell.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_vault_store_read_surface.py tests/test_vault_store_visibility_parity.py tests/test_tool_annotations.py tests/test_tool_schema_budget.py tests/test_agent_tool_surface.py tests/test_mcp_schema_fidelity.py tests/test_working_set_conversation_surface.py tests/test_capabilities_doc.py tests/test_link_providers.py tests/test_vocabulary_workflow.py $(ls tests/test_*ledger*.py tests/test_*latency_contract*.py tests/test_*egress*.py tests/test_*authorization_request*.py tests/test_mcp_output_schema_conformance.py 2>/dev/null)"
GUARD=$(grep -v '^#' tests/pr_guard_modules.txt | grep -v '^$')
ALL=$(for f in $MINE $NEAR $GUARD; do [ -f "$f" ] && echo "$f" || echo "missing module: $f" >&2; done | sort -u)
python -m pytest -q -p no:cacheprovider -n 4 --dist load --timeout 900 $ALL > $T/all.txt 2>&1
echo "== all modules"; grep -E '^E  |^FAILED|^ERROR|[0-9]+ passed|[0-9]+ failed|error' $T/all.txt | cut -c1-300 | tail -90
python scripts/generate-capabilities.py > $T/gen.txt 2>&1; python scripts/dump-tool-schemas.py >> $T/gen.txt 2>&1
echo "== generated"; tail -4 $T/gen.txt; git status --short | head; git diff | head -60
EVERMATTER_SCRAPECREATORS_API_KEY=k-12345 python scripts/measure-tool-schema-bytes.py | grep -E "read_public_page|search_public|TOTAL"
