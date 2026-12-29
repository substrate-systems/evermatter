#!/usr/bin/env bash
set -uo pipefail
cd "${W:?the checkout}"
export PYTHONPATH="$W/src${PYTHONPATH:+:$PYTHONPATH}"
uv pip install -q "pillow>=13" "av>=11,<19"
mapfile -t GUARDS < <(grep -E '^tests/' tests/pr_guard_modules.txt)
mapfile -t M < <({ printf '%s\n' tests/test_model_reaper.py tests/test_passage_matrix_residency.py tests/test_instant_start.py tests/test_governance_projected_runtime_lanes.py "${GUARDS[@]}"; ls tests/test_clip*.py tests/test_find*.py tests/test_read_door*.py; } | sort -u)
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 -rfEs "${M[@]}"
code=$?
python scripts/validate-public-artifacts.py --repository | tail -2
exit $code
