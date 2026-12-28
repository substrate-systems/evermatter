cd "$W"
export EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
export EVERMATTER_READERS_DRILL_PAGES=20000 EVERMATTER_ADMISSION_DRILL_LINKS=10000 EVERMATTER_ADMISSION_DRILL_UNITS=5
export EVERMATTER_SERVED_WRITE_DRILL_REQUIRE_TARGET=1 EVERMATTER_SERVED_WRITE_DRILL_TIMEOUT_SECONDS=13800 EVERMATTER_SERVED_WRITE_DRILL_REPORT="$T/served-write-load.json"
python -m pytest tests/test_served_write_load.py -p no:randomly -p no:cacheprovider -q -rP --basetemp "$T/bt" > "$T/out" 2>&1; R=$?
echo "== outcome"; grep -aE "^(FAILED|ERROR) |^E  |(passed|failed).* in [0-9]" "$T/out" | cut -c1-400 | tail -60
cat > "$T/show.py" <<'END_SHOW'
import json, sys
d = json.load(open(sys.argv[1]))
print(json.dumps(d.get("lineage_hub_holds"), indent=1))
print(json.dumps(d.get("qualification"), indent=1)[:6000])
END_SHOW
echo "== hold"; python "$T/show.py" "$T/served-write-load.json"
exit $R
