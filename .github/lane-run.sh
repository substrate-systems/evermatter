cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "links" tests/test_vocabulary_projection.py tests/test_vocabulary_delivery.py tests/test_vocabulary_recovery.py tests/test_vault_store_graph_readers.py tests/test_vault_store_served.py tests/test_epistemic_language_parity.py tests/test_epistemic_no_nudge_families.py
run "vectors" tests/test_vault_store_embeddings.py tests/test_embedding_vector_reuse.py
KEEP=$R
sed -i 's/chunks=\[text for text in chunks or \[\] if text not in stored_chunks\],/chunks=None,/; s/units=\[unit.content for unit in state.occurrences if unit.content not in stored_units\],/units=None,/' src/evermatter/embeddings.py; echo "BREAK the drain names no text (must fail)"; git diff --stat | tail -1
run "break" tests/test_vault_store_embeddings.py -k many_statements; git checkout -q -- src
sed -i 's/if prepared_state is not None else {}),/if False else {}),/' src/evermatter/embeddings.py; echo "BREAK a save names no text (must fail)"; git diff --stat | tail -1
run "break" tests/test_embedding_vector_reuse.py -k short_page; git checkout -q -- src
exit $KEEP
