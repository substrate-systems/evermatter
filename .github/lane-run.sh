cd "$W"
export EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
export EVERMATTER_READERS_DRILL_PAGES=20000 EVERMATTER_ADMISSION_DRILL_LINKS=10000 EVERMATTER_ADMISSION_DRILL_UNITS=5
export EVERMATTER_SERVED_WRITE_DRILL_REQUIRE_TARGET=1 EVERMATTER_SERVED_WRITE_DRILL_TIMEOUT_SECONDS=13800 EVERMATTER_SERVED_WRITE_DRILL_REPORT="$T/served-write-load.json"
python -m pytest tests/test_served_write_load.py -p no:randomly -p no:cacheprovider -q -rP --basetemp "$T/bt" > "$T/out" 2>&1; R=$?
echo "== outcome"; grep -aE "^(FAILED|ERROR) |^E  |(passed|failed).* in [0-9]" "$T/out" | cut -c1-400 | tail -60
cat > "$T/show.py" <<'END_SHOW'
import json, sys
d = json.load(open(sys.argv[1]))
print("top", sorted(d))
for cell, report in (d.get("cells") or {}).items():
    for arm, values in (report.get("arms") or {}).items():
        for metric, value in (values.get("measurements") or {}).items():
            flat = {k: v for k, v in value.items() if not isinstance(v, (dict, list))} if isinstance(value, dict) else value
            print("ROW", cell, arm, metric, json.dumps(flat)[:420])
    print("CMP", cell, json.dumps(report.get("comparison"))[:1500])
END_SHOW
echo "== values"; python "$T/show.py" "$T/served-write-load.json"
exit $R
