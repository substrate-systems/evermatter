set -u
uv run --frozen --python 3.13 python -m pytest -q -s --timeout=300 tests/test_zz_close.py 2>&1 | tail -60
