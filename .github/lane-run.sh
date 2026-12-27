set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
mkdir -p $T/xdg $T/es $T/ev
python -m pytest -q -vv --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake.py tests/test_write_intake_carried.py tests/test_write_intake_supersede.py tests/test_write_intake_one_rule.py tests/test_write_intake_notice.py tests/test_write_no_loss_unknown.py tests/test_write_no_loss_late.py > $T/out 2>&1
grep '^FAILED\|^ERROR' $T/out | cut -c1-240
tail -1 $T/out
echo "== OUT"
awk '/= FAILURES =/{f=1}/short test summary/{f=0}f' $T/out | cut -c1-900 | head -3000
