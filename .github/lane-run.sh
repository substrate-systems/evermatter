cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "vectors" tests/test_vault_store_embeddings.py $(ls tests/test_embedding*.py tests/test_semantic_index*.py tests/test_recall_migration*.py tests/test_passage_evidence*.py tests/test_corpus_aware.py tests/test_runtime_resources*.py tests/test_claims.py 2>/dev/null)
run "guards" tests/test_scaffold_no_leak.py tests/test_user_notes*.py
KEEP=$R
sed -i 's/needed = {"chunks": chunks or \[\], "units": \[unit.content for unit in state.occurrences\]}/needed = {"chunks": chunks or [], "units": []}/' src/evermatter/embeddings.py; echo "BREAK statements are not reused (must fail)"; git diff --stat | tail -1
run "break" tests/test_vault_store_embeddings.py -k many_statements; git checkout -q -- src
sed -i 's/named = None if texts is None else {text: text for text in texts}/named = None/' src/evermatter/embedding_index.py; echo "BREAK every vector is read (must fail)"; git diff --stat | tail -1
run "break" tests/test_embedding_vector_reuse.py -k new_text_needs; git checkout -q -- src
exit $KEEP
