#!/usr/bin/env bash
set -uo pipefail
cd "${W:?the checkout}"
export PYTHONPATH="$W/src${PYTHONPATH:+:$PYTHONPATH}"
mapfile -t GUARDS < <(grep -E '^tests/' tests/pr_guard_modules.txt)
mapfile -t M < <({ grep -lE "workflow.skills|package_skills|cloud_plugins|_scaffold" tests/test_*.py; printf '%s\n' tests/test_public_pages.py "${GUARDS[@]}"; } | sort -u)
python -m pytest -q -p no:cacheprovider -n 4 --timeout 900 -rfE "${M[@]}"
