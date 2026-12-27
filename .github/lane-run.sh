cd "$W"
bash scripts/ci-install-restic.sh; export PATH="$RUNNER_TEMP/restic:$PATH"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
F=tests/test_cell_store_backup.py; cp $F $T/keep.py
sed -i 's/^            time.sleep(0.05)$/            print("RETRIED", getattr(refused, "code", None) or type(refused).__name__, flush=True)\n            time.sleep(0.05)/' $F; cp $F $T/orig.py
one() { python -m pytest -q -p no:xdist -p no:cacheprovider --timeout 300 --tb=short -rP -s --basetemp /tmp/nv$1 $F > $T/r$1.log 2>&1; }
n=0; bad=0
for s in 6 6 6 6 6 6 6 6; do
  sed "s/^        os.kill(writer.pid, signal.SIGCONT)/        time.sleep($s)\n        os.kill(writer.pid, signal.SIGCONT)/" $T/orig.py > $F
  P=""; for k in 1 2 3 4 5 6 7 8; do one $n-$k & P="$P $!"; done; wait $P
  for k in 1 2 3 4 5 6 7 8; do f=$T/r$n-$k.log; if ! grep -q "1 passed" $f; then bad=$((bad+1)); echo "== FAILED freeze $s run $n-$k"; [ $bad -le 3 ] && { echo "== every error, in order"; grep -nE "^[A-Za-z_.]+(Error|Busy|Exception|Refusal|Served|Boundary)\b" $f | cut -c1-240 | head -30; echo "== the child's end"; awk '/^Process SpawnProcess/{p=1} p' $f | grep -vE '^\s+\^|^    ' | cut -c1-200 | head -60; grep -E "^E  |^FAILED" $f | cut -c1-200 | tail -5; }; fi; done
  n=$((n+1)); echo "== round $n (freeze $s) done, failed so far $bad"
done
cp $T/keep.py $F
echo "== retries per run: failed runs $bad"
for f in $T/r*.log; do grep -h "RETRIED" $f | sort | uniq -c | tr "\n" ";"; echo; done | sort | uniq -c | sed "s/^/== /"
