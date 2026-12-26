cd "$W"; export PYTHONPATH=src
python scripts/refresh-skill-contract.py 2>&1 | tail -2; python scripts/dump-tool-schemas.py 2>&1 | tail -2; python scripts/cloud-plugin.py build 2>&1 | tail -2
python -m evermatter package-skills --plugin-root plugins/claude-code 2>&1 | tail -2; python scripts/generate-capabilities.py 2>&1 | tail -2
git checkout -q plugins/claude-code/.claude-plugin/plugin.json; git status --short | head -60
git add -A; echo GEN_BEGIN; git diff --cached --binary HEAD | gzip -9 | base64 -w 200; echo GEN_END
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 tests/test_authorization_request_context.py tests/test_batched_speech.py tests/test_diarize_named.py tests/test_enroll_from_recording.py tests/test_enroll_speaker_cli.py tests/test_epistemic_review_queues.py tests/test_extract.py tests/test_media_background_restore.py tests/test_media_child_out_of_memory.py tests/test_media_worker.py tests/test_preferred_command_names.py tests/test_reserved_admin_paths.py tests/test_speaker_attribution.py tests/test_speaker_links.py tests/test_speech_terms_reader.py tests/test_state_root_placement.py tests/test_tool_schema_budget.py tests/test_voice_prints.py tests/test_voice_profiles.py tests/tui/test_voice_screen.py  $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ') tests/test_media_jobs*.py > $T/new.txt 2>&1
echo "exit $?"
tail -25 $T/new.txt | cut -c1-240
grep -E '^E  |^FAILED|^ERROR|passed|failed' $T/new.txt | cut -c1-230 | tail -90
