cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
# Repeats the move into the store under load until it is refused, and prints the whole reason.
END=$(( $(date +%s) + 3000 )); n=0
while [ $(date +%s) -lt $END ]; do
  n=$((n+1))
  python -m pytest -q -n 8 --timeout 900 --basetemp /tmp/m tests/test_vault_store_visibility_parity.py tests/test_vault_store_resident_corpus.py > $T/m.log 2>&1 && continue
  if grep -q "assert 1 == 0" $T/m.log; then echo "== refused in round $n"; grep -n -A45 "Captured std" $T/m.log | cut -c1-500 | head -160; exit 1; fi
  echo "== round $n failed otherwise"; grep -E '^FAILED|^ERROR' $T/m.log | cut -c1-200 | head -5
done
echo "== $n rounds passed without a refusal"
