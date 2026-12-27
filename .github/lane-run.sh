cd "$W"
bash scripts/ci-install-restic.sh; export PATH="$RUNNER_TEMP/restic:$PATH"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
git fetch -q --depth 1 origin tag v0.167.0 || echo "tag not fetched"
O="tests/test_wide_change_page_saves.py tests/test_sensitivity_lineage_pages_without_graph_rows.py tests/test_vault_store_read_surface.py"
show() { grep -E '^FAILED|^ERROR| passed| failed|^E  .*Error' $1 | cut -c1-260 | tail -30; }
echo "== this tree: the move and the cell start"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_backup.py tests/test_cell_store.py tests/test_cell_store_backup.py tests/test_cell_store_collections.py tests/test_cell_store_held_rows.py tests/test_cell_store_interrupted.py tests/test_cell_store_protocol.py tests/test_vault_store_default_migration.py  tests/test_vault_store_marker.py tests/test_vault_store_projector.py tests/test_vault_store_migration.py > $T/a.log 2>&1; R=$?; show $T/a.log
echo "== this tree: the three open ones"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv $O > $T/b.log 2>&1; show $T/b.log
git checkout -q HEAD^ -- src tests
echo "== main: the three open ones"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv $O > $T/c.log 2>&1; show $T/c.log
exit $R
