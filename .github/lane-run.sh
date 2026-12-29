#!/usr/bin/env bash
# The voices and names change after its join with the page reader: its own tests, the guards and the reads.
set -uo pipefail
cd "${W:?the checkout}"
export PYTHONPATH="$W/src${PYTHONPATH:+:$PYTHONPATH}"
mapfile -t GUARDS < <(grep -E '^tests/' tests/pr_guard_modules.txt)
mapfile -t M < <({ printf '%s\n' tests/test_authorization_request_context.py tests/test_batched_speech.py \
  tests/test_bootstrap_core.py tests/test_diarize_named.py tests/test_enroll_from_recording.py tests/test_enroll_speaker_cli.py \
  tests/test_epistemic_review_queues.py tests/test_extract.py tests/test_media_background_restore.py \
  tests/test_media_child_out_of_memory.py tests/test_media_worker.py tests/test_preferred_command_names.py \
  tests/test_reserved_admin_paths.py tests/test_runtime_resources.py tests/test_speaker_attribution.py tests/test_speaker_links.py \
  tests/test_speech_terms_reader.py tests/test_state_root_placement.py tests/test_tool_schema_budget.py tests/test_voice_prints.py \
  tests/test_voice_profiles.py tests/test_mcp_schema_fidelity.py tests/test_graph_value_benchmark.py tests/test_working_set_heat.py \
  tests/test_every_read_leaves_out_a_replaced_source.py tests/test_every_reading_mode_and_a_closed_folder.py \
  tests/test_access_doors.py tests/test_no_answer_confirms_a_guess.py "${GUARDS[@]}"; ls tests/test_public_page*.py; } | sort -u)
python -m pytest -q -p no:cacheprovider -n 4 --timeout 900 -rfE "${M[@]}"
code=$?
python scripts/validate-public-artifacts.py --repository | tail -2
exit $code
