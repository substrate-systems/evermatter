#!/usr/bin/env bash
set -uo pipefail
cd "${W:?}"; export PYTHONPATH="$W/src"
python -m pytest -q -p no:cacheprovider -n 4 --timeout 600 -rfE tests/test_source_removal*.py tests/test_vault_store_removal*.py tests/test_store_service_captures.py tests/test_source_eraser*.py
