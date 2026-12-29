cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
show() { grep -E "^(FAILED|ERROR)|^E  |passed|failed" | cut -c1-300; }
python -m pytest -q -rA -n 4 --timeout 300 -p no:cacheprovider tests/test_vault_store_default_migration.py tests/test_vault_store_availability.py tests/test_init.py tests/test_collection_store_export.py 2>&1 | show; R=${PIPESTATUS[0]}
echo "== without the repairs"
python - <<'PY'
for p, a, b in (("src/evermatter/vault_store/default_migration.py", "return _lease_of_another_vault(Path(vault_root).resolve())", "return None"),
                ("src/evermatter/collection_store/authority.py", '''or not isinstance(intent["collections"], list)):
        _invalid()''', '''or not isinstance(intent["collections"], list) or not intent["collections"]):
        _invalid()''')):
    s = open(p).read(); assert s.count(a) == 1, p; open(p, "w").write(s.replace(a, b))
PY
python -m pytest -q -rA --timeout 300 -p no:cacheprovider tests/test_vault_store_default_migration.py -k "second_vault or without_collections" 2>&1 | show
exit $R
