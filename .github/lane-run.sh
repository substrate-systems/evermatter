cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
mkdir -p "$T/plug"
cat > "$T/plug/plant_key.py" <<'PY'
"""Give every new collection store of this test run a key in store_meta that its release does not know."""
import os


def pytest_sessionstart(session):
    from evermatter.collection_store import schema

    whole = schema._migrate_to_1

    def planted(conn):
        whole(conn)
        conn.execute("INSERT INTO store_meta(key, value) VALUES ('vault_store_clean_up', 'owed')")
        with open(os.environ["PLANTED"], "a") as seen:
            seen.write("1\n")

    schema._migrate_to_1 = planted
PY
older() {
  release=$1; shift
  echo "=== $release"
  git fetch -q --depth 1 origin "refs/tags/$release:refs/tags/$release" || return 9
  rm -rf "$T/old"; git worktree prune; git worktree add -q --detach "$T/old" "$release" || return 9
  cd "$T/old"
  export PYTHONPATH="$T/old/src:$T/plug" PLANTED="$T/planted-$release"
  python -c "import evermatter; print('code', evermatter.__file__)"
  python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider -p plant_key -o timeout=180 "$@" > "$T/out" 2>&1
  echo "planted stores $(wc -l < "$PLANTED")"
  tail -1 "$T/out"
  grep -E "^(FAILED|ERROR) tests" "$T/out" | cut -c1-260 | head -40
  ids=$(grep -E "^(FAILED|ERROR) tests" "$T/out" | awk '{print $2}' | sort -u | head -60)
  if [ -n "$ids" ]; then
    echo "=== $release, the same tests without the key"
    python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider -o timeout=180 $ids > "$T/out" 2>&1
    tail -1 "$T/out"
    grep -E "^(FAILED|ERROR) tests" "$T/out" | cut -c1-260 | head -40
  fi
  cd "$W"; unset PYTHONPATH
}
COMMON="tests/test_vault_store_migration.py tests/test_vault_store_marker.py tests/test_vault_store_default_migration.py tests/test_cell_store.py tests/test_collection_store_migration.py tests/test_vault_portability.py tests/test_cloud_operator_portability.py"
older v0.263.0 $COMMON tests/test_cell_store_backup.py tests/test_cell_store_collections.py tests/test_cell_store_interrupted.py tests/test_cell_store_protocol.py
older v0.262.0 $COMMON
