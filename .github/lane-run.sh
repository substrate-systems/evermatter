set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
export PYTHONPATH="$W/src:$W/tests" EVERMATTER_DISABLE_EMBEDDINGS=1
part() { echo "== $*"; timeout 1500 "$PY" -m pytest -q -n 4 -rfE --tb=short "$@" 2>&1 | grep -E "^E  |passed|failed|^FAILED|^ERROR|error" | cut -c1-400 | head -40; }
part tests/test_due_list_release.py tests/test_due_state_serve_memo.py tests/test_due_state_projection.py
part tests/test_closed_folders_in_replies.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_excluded_page_decisions.py
part tests/test_access_doors.py tests/test_access.py
