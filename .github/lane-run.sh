#!/bin/bash
# The test modules that the joined change touches or that read the joined texts.
cd "$W" || exit 1
export XDG_STATE_HOME="$T/state" TMPDIR="$T/tmp"; mkdir -p "$XDG_STATE_HOME" "$TMPDIR"
python -m pytest -q -p no:cacheprovider -n 4 --tb=short \
  tests/test_acceptance_run.py tests/test_antigravity_grok_hooks.py tests/test_antigravity_log_hooks.py \
  tests/test_capture_nudge_files.py tests/test_incident_helper_file_cases.py tests/test_incident_server_child.py \
  tests/test_incident_replay_set.py tests/test_profile_write_guard.py tests/test_retrieve_inject.py \
  tests/test_retrieve_nudge_working_set.py tests/test_working_set_conversation_surface.py \
  tests/test_activate_context_surface.py tests/test_episode_nudge.py tests/test_memory_loop_observation.py tests/test_native_session_context.py tests/test_write_intake_notice.py tests/test_tool_schema_budget.py tests/test_cloud_plugins.py \
  $(ls tests/test_write_intake*.py tests/test_*video*.py tests/test_*hook*.py | grep -v -e test_write_intake_notice -e grok_hooks -e log_hooks | sort -u) \
  $(grep -v '^#' tests/pr_guard_modules.txt | grep '\.py') 2>&1 | tail -n 60
