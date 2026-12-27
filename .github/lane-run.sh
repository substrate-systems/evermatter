# The review probes first, then the test files nearest to the change.
set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
PY="$W/.venv/bin/python"; export PYTHONPATH="$W/src:$W/tests"
timeout 400 "$PY" -m pytest -q -s --tb=short tests/test_review_due_probe.py 2>&1 | grep -E "PROBE|passed|failed|^E  " | cut -c1-900
mapfile -t files < <(ls tests/test_due_state*.py tests/test_media*.py tests/test_preserve*.py tests/test_attention.py tests/test_artifact_role*.py tests/test_backfill.py tests/test_capture_backfill*.py tests/test_evidence_custody*.py tests/test_identity_rewrite*.py tests/test_markdown_original_repair*.py tests/test_speech_attach*.py tests/test_relocation_repoint.py tests/test_pooled_media_processing.py tests/test_source_backlog_projection.py tests/test_extraction_parts*.py tests/test_duplicate_fold*.py tests/test_*due*queue*.py 2>/dev/null; grep -vE '^(#|$)' tests/pr_guard_modules.txt)
mapfile -t files < <(printf '%s\n' "${files[@]}" | sort -u)
echo "== ${#files[@]} files"
parts=4; size=$(( (${#files[@]} + parts - 1) / parts )); bad=0
for ((n = 0; n < parts; n++)); do
  from=$SECONDS; timeout 700 "$PY" -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=180 "${files[@]:n*size:size}" > /tmp/part.txt 2>&1; rc=$?; [ $rc = 0 ] || bad=1
  echo "== part $((n + 1)) of $parts: exit $rc after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-420
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-220 | awk '/^___/ {n = 0} n++ < 7' | head -40
done
exit $bad
