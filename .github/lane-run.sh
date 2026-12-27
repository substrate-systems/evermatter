set -o pipefail
cd "$W"
python -m pytest -q -n 4 --tb=line -rfE -p no:cacheprovider --timeout 300 tests/test_skills_context.py tests/test_skill_propagation.py tests/test_lag_speaks_of_the_readers_pages.py tests/test_connector_profiles.py tests/test_read_engine_recall_day.py 2>&1 | grep -E "^(FAILED|ERROR|E  )|passed|failed" | cut -c1-400
