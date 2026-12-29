set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cp tests/test_collection_original_contract.py /tmp/case.py
for v in v0.264.0 v0.265.0; do
  git fetch -q --depth 1 origin "refs/tags/$v" || exit 3
  D=$RUNNER_TEMP/$v; git worktree add -q --detach "$D" FETCH_HEAD || exit 3
  cp /tmp/case.py "$D/tests/test_collection_original_contract.py"
  echo "== $v $(cd "$D" && git log -1 --format='%h %s')"
  (cd "$D" && PYTHONPATH="$D/src" python -c 'import evermatter; print(evermatter.__file__)' && PYTHONPATH="$D/src" timeout 900 python -m pytest -q -rfE --tb=line -p no:cacheprovider tests/test_collection_original_contract.py -k "default_migration or keeps_the_meaning or back_to_the_imported" 2>&1 | grep -E '^(FAILED|ERROR|E )|passed|failed' | cut -c1-260 | tail -20)
done
