cd "$W"
export EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_RECORDS_DRILL_ROWS=5000,100000 EVERMATTER_RECORDS_DRILL_SECONDS=60 EVERMATTER_RECORDS_DRILL_REPEATS=3 EVERMATTER_RECORDS_DRILL_REPORT=$T/records.json
python -m pytest tests/test_records_contention_drill.py -p no:randomly -p no:xdist -q --timeout 6600 > $T/records.log 2>&1
code=$?
grep -E '^E  | passed| failed|^FAILED' $T/records.log | cut -c1-400 | head -40
ls -la $T/records.json
exit $code
