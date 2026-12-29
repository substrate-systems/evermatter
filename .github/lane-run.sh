cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
show() { grep -E -A4 "^(FAILED|ERROR)|^E  |passed|failed|^AGAIN|^ROW" | cut -c1-1800; }
cp src/evermatter/writer_lease.py "$T/repaired.py"
echo "== without the repair"
git show HEAD^:src/evermatter/writer_lease.py > src/evermatter/writer_lease.py
python -m pytest -q -rA -n 4 --timeout 300 -p no:cacheprovider tests/test_vault_store_redeem.py 2>&1 | show
echo "== with the repair"
cp "$T/repaired.py" src/evermatter/writer_lease.py
python -m pytest -q -rA -n 4 --timeout 300 -p no:cacheprovider tests/test_vault_store_redeem.py 2>&1 | show; R=${PIPESTATUS[0]}
echo "== neighbours"
python -m pytest -q -n 4 --timeout 300 -p no:cacheprovider tests/test_write_intake_redeem.py tests/test_cloud_kept_save.py tests/test_capture_nudge_episode.py tests/test_cloud_source_refresh.py tests/test_connected_sources.py tests/test_record_public_surface.py  tests/test_vault_store_save_warm.py 2>&1 | tail -15 | cut -c1-600; R2=${PIPESTATUS[0]}
echo "EXIT-PARTS $R $R2"; [ $R -eq 0 ] && [ $R2 -eq 0 ]
