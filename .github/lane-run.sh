export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests:benchmarks PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
export XDG_STATE_HOME=$(mktemp -d /tmp/state.XXXXXXXX)
env -u T -u W python -m pytest -q --tb=short -p no:cacheprovider --timeout=600 tests/test_upload_block.py tests/test_one_step_upload.py tests/test_upload_sessions.py tests/test_upload_endpoint.py 2>&1 | grep -aE "^(FAILED|ERROR) |passed|failed|^E  " | cut -c1-300
