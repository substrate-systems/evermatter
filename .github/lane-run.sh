cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py 2>&1 | tail -15
