#!/bin/bash
# One module that the pull request tier does not select for this change.
cd "$W" || exit 1
export XDG_STATE_HOME="$T/state" TMPDIR="$T/tmp"; mkdir -p "$XDG_STATE_HOME" "$TMPDIR"
python -m pytest -q -p no:cacheprovider tests/test_incident_replay_set.py tests/test_incident_helper_file_cases.py 2>&1 | tail -n 40
