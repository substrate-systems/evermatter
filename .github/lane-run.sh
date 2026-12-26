cd "$W"
export EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
run() {
  echo "ARM $1"
  timeout 14m python -m pytest -p no:cacheprovider -q -n 3 --timeout 600 --basetemp "$T/tmp-$1" \
    tests/test_records_unproven_release.py tests/test_sensitivity_lineage_pages_without_graph_rows.py > "$T/log-$1-a.txt" 2>&1
  timeout 14m python -m pytest -p no:cacheprovider -q --timeout 600 --basetemp "$T/tmp-$1" \
    tests/test_vault_store_visibility_parity.py -k "observe_memory" > "$T/log-$1-b.txt" 2>&1
  grep -ahE "^(FAILED|ERROR) |[0-9]+ (passed|failed)" "$T/log-$1-a.txt" "$T/log-$1-b.txt" | cut -c1-260
  rm -rf "$T/tmp-$1"
}
run after-1
git apply tests/zz_before.patch && echo "sources from before"
run before-1
run before-2
git apply -R tests/zz_before.patch
run after-2
