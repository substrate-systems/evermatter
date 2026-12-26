cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh || echo "restic step failed"
export PATH="$RUNNER_TEMP/restic:$PATH"
git fetch -q --depth 1 origin tag v0.167.0 || echo "tag step failed"
python -m pytest -q -n 4 --dist worksteal --timeout 900 --basetemp /tmp/nv tests/test_cell_backup.py tests/test_cloud_operator_portability.py tests/test_cloud_restore_permission.py tests/test_vault_store_drained_export.py tests/test_vault_store_projector.py tests/test_vault_store_resident_corpus.py > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -40
echo "== HOME SIDE, one module: failures are expected"
python -m pytest -q --timeout 300 --basetemp "$T/tmp" tests/test_cloud_operator_portability.py -k "validation or publication_rechecks" > $T/home.log 2>&1
grep -E '^FAILED| passed| failed' $T/home.log | cut -c1-200 | tail -12
exit $R
