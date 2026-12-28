set -u
py(){ uv run --frozen --python 3.13 python "$@"; }
echo "== STEPS"; py -m pytest -q -s --timeout=300 tests/test_zz_close.py 2>&1 | tail -40
if [ -f .github/diag.py ]; then py .github/diag.py; fi
echo "== TESTS"; py -m pytest -q -rfE --tb=short --timeout=300 tests/test_capture_attempts.py tests/test_capture_attempt_surfaces.py tests/test_batch_payload_custody.py $(ls tests/test_source_native_custody*.py tests/test_source_payload_custody*.py 2>/dev/null) > t.txt 2>&1; b=$?
grep -E "^PACE DIFF|PACE DIFF" t.txt | sed 's/[A-Za-z0-9_.-]*\.md/PAGE/' | sort | uniq -c | sort -rn | head -40
grep -E "^(FAILED|ERROR)|passed|failed" t.txt | cut -c1-300 | tail -60
[ $b = 0 ] || tail -150 t.txt | cut -c1-300
exit $b
