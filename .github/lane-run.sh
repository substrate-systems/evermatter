set -u; cd "$W"
rc=0
git rev-parse --is-inside-work-tree; git ls-files | wc -l
python -m ruff check scripts/ci_change_scope.py scripts/merge_queue.py native/run_tests.py tests/test_ci_reliability_contract.py tests/test_merge_queue.py || rc=1
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile -rfEs tests/test_ci_reliability_contract.py tests/test_merge_queue.py || rc=1
python -m pytest -q -p no:cacheprovider -v "tests/test_ci_reliability_contract.py" -k "partition_the_lean_suite_exactly or builds_the_engine or can_alter_the_engines_replies" || rc=1
exit $rc
