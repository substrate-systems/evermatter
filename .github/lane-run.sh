cd "$W"; export PYTHONPATH=src
python scripts/refresh-skill-contract.py 2>&1 | tail -2; python scripts/dump-tool-schemas.py 2>&1 | tail -2; python scripts/cloud-plugin.py build 2>&1 | tail -2
python -m evermatter package-skills --plugin-root plugins/claude-code 2>&1 | tail -2; python scripts/generate-capabilities.py 2>&1 | tail -2
git checkout -q plugins/claude-code/.claude-plugin/plugin.json; git status --short | head -60
git add -A; echo GEN_BEGIN; git diff --cached --binary HEAD | gzip -9 | base64 -w 200; echo GEN_END
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_agent_tool_surface.py tests/test_cloud_cell.py tests/test_link_acquisition_media_text.py tests/test_link_resolver_child.py tests/test_preferred_command_names.py tests/test_tool_annotations.py tests/test_tool_schema_budget.py tests/test_vault_store_read_surface.py tests/test_vault_store_visibility_parity.py tests/test_video_research.py tests/test_working_set_conversation_surface.py  $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ') > $T/new.txt 2>&1
grep -E '^E  |^FAILED|^ERROR|passed|failed' $T/new.txt | cut -c1-230 | tail -90
