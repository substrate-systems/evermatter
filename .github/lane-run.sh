cd "$W"
bash scripts/ci-install-restic.sh; export PATH="$RUNNER_TEMP/restic:$PATH"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
go() { for i in 1 2 3 4 5 6; do python -m pytest -q -p no:xdist --timeout 300 --tb=short --basetemp /tmp/nv tests/test_cell_store_backup.py > $T/p.log 2>&1; tail -1 $T/p.log; grep -E '^(tests|src|/).*: in |^E  ' $T/p.log | cut -c1-220 | tail -14; done; }
echo "== this tree"; go
for k in 1 2 3 4; do (cd $T && python -c "import time;t=time.time()
while time.time()-t<420: pass") & done
echo "== this tree, busy machine"; go
git checkout -q HEAD^ -- src tests
echo "== main, busy machine"; go
