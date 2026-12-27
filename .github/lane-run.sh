cd "$W"
bash scripts/ci-install-restic.sh; export PATH="$RUNNER_TEMP/restic:$PATH"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
F=tests/test_cell_store_backup.py; cp $F $T/orig.py
for s in 1 7 7 12; do
  sed "s/^        os.kill(writer.pid, signal.SIGCONT)/        time.sleep($s)\n        os.kill(writer.pid, signal.SIGCONT)/" $T/orig.py > $F
  echo "== freeze of $s s"
  python -m pytest -q -p no:xdist --timeout 300 --tb=short -rA --basetemp /tmp/nv $F > $T/p.log 2>&1
  grep -E "^(E  |FAILED)|passed|failed|Error|Refus|code=|^  File .*(evermatter|tests)/" $T/p.log | cut -c1-230 | tail -34
done
cp $T/orig.py $F
