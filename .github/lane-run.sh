# Every test file that names a function which this pull request changes, in parts.
set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
PY="$W/.venv/bin/python"; export PYTHONPATH="$W/src:$W/tests"
mapfile -t files < <(grep -lE "due_list_filter|stored_row_filter|served_entries|direct_text_references|resolve_origin_input|retained_inputs|compiled_history|caller_admission|_require_item|records\.(append|update|bulk_upsert)" tests/test_*.py | sort)
echo "== ${#files[@]} files"
size=$(( (${#files[@]} + 5) / 6 )); bad=0
for n in 0 1 2 3 4 5; do
  from=$SECONDS; timeout 1500 "$PY" -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=180 "${files[@]:n*size:size}" > /tmp/part.txt 2>&1; rc=$?; [ $rc = 0 ] || bad=1
  echo "== part $((n + 1)) of 6: exit $rc after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-420
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-220 | awk '/^___/ {n = 0} n++ < 7' | head -60
done
exit $bad
