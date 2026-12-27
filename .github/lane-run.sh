set -o pipefail
cd "$W"
python -m pytest -q -n 4 --tb=short -rfE -p no:cacheprovider --timeout 300 tests/test_session_profile.py tests/test_session_profile_hook.py tests/test_domain_profiles.py $(grep -v "^#" tests/pr_guard_modules.txt | tr "\n" " ") 2>&1 | grep -E "^(FAILED|ERROR|E  )|passed|failed" | cut -c1-400
