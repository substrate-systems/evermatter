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
timeout 3000 python -m pytest -q -p no:cacheprovider -n 4 --timeout 900 tests/test_voice_*.py tests/test_speaker_*.py tests/test_enroll_speaker_cli.py tests/test_attention*.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_closed_folders_in_replies.py tests/test_tool_schema_budget.py > $T/p.txt 2>&1; echo "pytest exit $?"; grep -E '^(FAILED|ERROR)|^E  ' $T/p.txt | cut -c1-600 | head -50; tail -3 $T/p.txt | cut -c1-300
