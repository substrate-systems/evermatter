set -u; cd "$W"
rc=0
F=tests/test_ci_reliability_contract.py
RULE=test_a_change_to_an_access_rule_that_the_engines_tests_use_builds_the_engine
echo "== both files whole"
git rev-parse --is-inside-work-tree
python -m pytest -q -p no:cacheprovider -n 4 --dist loadfile -rfEs $F tests/test_merge_queue.py || rc=1
echo "== each entry taken out: the rule test has to be red"
for entry in src/evermatter/reserved_paths.py src/evermatter/collection_store/ownership.py; do
  cp scripts/ci_change_scope.py /tmp/scope.keep
  sed -i "s#\"$entry\",##" scripts/ci_change_scope.py
  if python -m pytest -q -p no:cacheprovider $F -k $RULE > /tmp/red.txt 2>&1; then echo "NOT RED without $entry"; rc=1; else echo "RED without $entry"; grep -E '^E  ' /tmp/red.txt | head -6; fi
  cp /tmp/scope.keep scripts/ci_change_scope.py
done
git diff --quiet scripts && echo "the script is as committed"
echo "== the Python of the engine jobs"
python - > /tmp/check.sh <<'PY'
import yaml
jobs = yaml.safe_load(open(".github/workflows/ci.yml"))["jobs"]
assert jobs["read-engine-build"]["env"]["UV_PYTHON"] == jobs["read-engine-tests"]["env"]["UV_PYTHON"] == "3.13"
print(next(line for step in jobs["read-engine-tests"]["steps"] for line in step.get("run", "").splitlines() if "sys.version_info" in line))
PY
cat /tmp/check.sh
mkdir -p /tmp/py/.venv; cp pyproject.toml uv.lock /tmp/py/
( cd /tmp/py; unset VIRTUAL_ENV; export UV_PROJECT_ENVIRONMENT=/tmp/py/.venv
  rm -rf .venv; uv sync --frozen -q --no-install-project --python 3.14; bash /tmp/check.sh; echo "with 3.14: rc=$? (1 is right)"
  UV_PYTHON=3.13 uv sync --frozen -q --no-install-project; bash /tmp/check.sh; echo "with UV_PYTHON 3.13 over that environment: rc=$? (0 is right)" )
exit $rc
