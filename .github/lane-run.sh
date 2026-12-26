cd "$W"; export PYTHONPATH=src; set -o pipefail
r() { "$@" > $T/o.txt 2>&1; c=$?; echo "exit $c: $*"; [ $c = 0 ] || tail -8 $T/o.txt | cut -c1-400; }
r python scripts/refresh-skill-contract.py
r python scripts/dump-tool-schemas.py
r python -m evermatter package-skills --plugin-root plugins/claude-code
r python scripts/generate-capabilities.py
r python scripts/cloud-plugin.py build
r python scripts/cloud-plugin.py check
git checkout -q plugins/claude-code/.claude-plugin/plugin.json; git status --short | wc -l; git status --short | head -80
git add -A; echo GEN_BEGIN; git diff --cached --binary HEAD | gzip -9 | base64 -w 200; echo GEN_END
r python -m pytest -q -p no:cacheprovider -n 4 --timeout 900 tests/test_directory_edition.py tests/test_cloud_plugin*.py tests/test_tool_schema_budget.py tests/test_scaffold_no_leak.py
tail -3 $T/o.txt | cut -c1-250
