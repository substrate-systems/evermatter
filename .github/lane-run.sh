export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests:benchmarks PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1
export XDG_STATE_HOME=$(mktemp -d /tmp/state.XXXXXXXX)
one() { n=$(basename "$1" .py); python -m pytest -q --tb=short -p no:cacheprovider --timeout=600 "$1" > "$T/$n" 2>&1; echo "$1 exit=$?"; grep -aE '^(FAILED|ERROR) |(passed|failed|error)' "$T/$n" | cut -c1-240 | tail -12; }
export -f one
printf '%s\n' tests/test_connector_profiles.py tests/test_recall_reply_fits.py tests/test_dismissal_guidance_places.py tests/test_activate_context_surface.py tests/test_recall_reply_fits_real.py tests/test_mcp_schema_fidelity.py tests/test_tool_schema_budget.py tests/test_tool_surface_contract.py tests/test_domain_profiles.py | xargs -P 3 -I{} bash -c 'one {}'
for f in "$T"/test_*; do grep -aq "^FAILED\|^ERROR" "$f" && { echo "== $f"; grep -aE "^E  " "$f" | head -30 | cut -c1-300; }; done; true
