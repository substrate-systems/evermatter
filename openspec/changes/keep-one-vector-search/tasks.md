## 1. Removal

- [x] 1.1 Remove the `vec0` and quantized search with their settings, their writes beside every sidecar write and their doctor check. Verify: no module under `src/` imports `vecstore` or `vector_index_common`.
- [x] 1.2 Remove `sqlite-vec` from `pyproject.toml` and the lock files. Verify: the lock files differ only by that package.
- [ ] 1.3 Remove the option from the latency curve and the setting from the benchmark profiles. Verify: the memorybench, LME and membench tests.

## 2. Proof

- [x] 2.1 A sidecar that holds `vec0` tables opens, takes writes, is searched, purged and rebuilt without the extension, and the schema walk passes. Verify: `tests/test_vault_store_sidecar_registry.py`.
- [ ] 2.2 The default search is unchanged. Verify: the golden retrieval, embedding and CLIP tests.

## 3. Proof on a real install

- [ ] 3.1 After the release, one search on an install with its own sidecar answers as before, and doctor passes. Verify: the date and what was seen.
