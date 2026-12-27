cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
python -m pytest -q -n 4 --timeout 900 --basetemp /tmp/a0 tests/test_semantic_connectivity_lane.py tests/test_corpus_build_steps.py tests/test_access.py > $T/a.log 2>&1; R=$?
echo "== links and access"; grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/a.log | cut -c1-300 | tail -20
for i in 1 2 3 4 5 6; do
  python -m pytest -q -n 8 --timeout 900 --basetemp /tmp/b$i tests/test_sensitivity_lineage.py > $T/b$i.log 2>&1 || { R=1; echo "== full error of round $i"; grep -vE '^\s*$' $T/b$i.log | grep -nE 'Error|error|refus|assert|code|WARN|Captured|FAILED|ERROR' | cut -c1-400 | tail -80; }
  echo "== round $i"; tail -1 $T/b$i.log
done
exit $R
