cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
echo "== new tests, four times"; for i in 1 2 3 4; do python -m pytest -q -p no:cacheprovider tests/test_records_reads_last_commit.py -k "renewal or outage or attempt or changes_twice" 2>&1 | grep -E "^(FAILED|ERROR)|^E  |passed|failed" | cut -c1-240; done
F=""; for f in $(grep -lE "writer_lease|_report_lock|store_thread_held|collection_store.*runtime|log_events|observability" tests/test_*.py); do F="$F $f"; done
F=$(echo $F | tr ' ' '\n' | grep -E "lease|collection_store|records_|read_gate|log_event|vault_store_served|observab|runtime_readiness" | tr '\n' ' '); echo "FILES $F"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F > $T/run.log 2>&1; R=$?
grep -E '^FAILED|^ERROR|^E  | passed| failed' $T/run.log | cut -c1-300 | tail -80
for t in $(grep -E '^FAILED' $T/run.log | awk '{print $2}' | head -12); do echo "again alone: $(python -m pytest -q -p no:cacheprovider "$t" 2>&1 | tail -1) $t"; done
exit $R
