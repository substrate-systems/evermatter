#!/bin/bash
# The two modules whose workers stopped in the loaded run, one after the other.
cd "$W" || exit 1
export XDG_STATE_HOME="$T/state" TMPDIR="$T/tmp"; mkdir -p "$XDG_STATE_HOME" "$TMPDIR"
python -m pytest -q -p no:cacheprovider -n 0 --tb=short --durations=8 \
  tests/test_cloud_plugins.py tests/test_membench_tool_selection_canonical.py 2>&1 | tail -n 40
