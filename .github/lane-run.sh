set -o pipefail
cd "$W"
export GITHUB_ENV="$T/env"
uv run --no-project --python 3.13 scripts/ci_install_release.py 0.106.0 "$T/older-reader" a3d18d3abbfcf93b4831950c033197b5ca3f6aecdd89756e6359ca5b51cba626 EVERMATTER_TEST_OLDER_READER_PYTHON 2>&1 | tail -n 3
OLD="$(sed -n 's/^EVERMATTER_TEST_OLDER_READER_PYTHON=//p' "$GITHUB_ENV")"
env -u T -u W -u GITHUB_ENV EVERMATTER_TEST_OLDER_READER_PYTHON="$OLD" python scripts/e2e_product_loop.py --budget-seconds 1200 --request-timeout 60 2>&1 | tail -n 60
echo "journey rc ${PIPESTATUS[0]}"
