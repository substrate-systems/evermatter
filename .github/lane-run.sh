cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rA -n 4 --basetemp "$T/bt" -p no:cacheprovider -o timeout=180 "$@" > "$T/out" 2>&1
  grep -E "^(PASSED|FAILED|ERROR) tests|^[0-9]+ (passed|failed)" "$T/out" | cut -c1-260
  grep -E "^E   +(Asser|assert|KeyE)" "$T/out" | cut -c1-300 | head -20
}
BOTH="tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py"
cat > "$T/plant.py" <<'PY'
"""Plant one fault in the rollback's clean-up."""
import pathlib
import sys

FAULTS = {
    "no-checkpoint": ("src/evermatter/vault_store/rollback.py", "emptied = writer.handle.checkpoint()", "emptied = True"),
    "debt-forgotten": ("src/evermatter/vault_store/marker.py", "        return CLEAN_UP_OWED\n", "        return None\n"),
    "no-vacuum": ("src/evermatter/vault_store/rollback.py", 'writer.connection.execute("VACUUM")', "pass"),
}
path, old, new = FAULTS[sys.argv[1]]
source = pathlib.Path(path).read_text()
assert source.count(old) == 1
pathlib.Path(path).write_text(source.replace(old, new))
PY
git checkout -q HEAD^ -- src || exit 9
run before -k "clean_up or compact or log_back" $BOTH
git checkout -q HEAD -- src || exit 9
for fault in no-checkpoint debt-forgotten no-vacuum; do
  python "$T/plant.py" $fault || exit 9
  run "$fault" -k "not durable_step" $BOTH
  git checkout -q HEAD -- src || exit 9
done
git status --short | head -5
run after $BOTH
