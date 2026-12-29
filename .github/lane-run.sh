set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
N=$RUNNER_TEMP/new; git fetch -q --depth 1 origin refs/tags/v0.265.0 && git worktree add -q --detach "$N" FETCH_HEAD || exit 3
prove() { # row old-version k files...
  local row=$1 old=$2 k=$3; shift 3
  for v in "$old" v0.265.0; do
    local D=$RUNNER_TEMP/$row-$v; git fetch -q --depth 1 origin "refs/tags/$v" && git worktree add -q --detach "$D" FETCH_HEAD || return
    for f in "$@"; do cp "$N/tests/$f" "$D/tests/$f"; done
    echo "== $row on $v"
    (cd "$D" && PYTHONPATH="$D/src" timeout 900 python -m pytest -q -rfE --tb=line -p no:cacheprovider $(printf 'tests/%s ' "$@") -k "$k" 2>&1 | grep -E '^(FAILED|ERROR)|passed|failed|error' | cut -c1-330 | tail -30)
  done; }
prove f7yshm5 v0.264.0 "test_" test_header_link_quoting.py
cp .github/lane-two-busy.py "$N/tests/test_two_busy_answers.py"
prove bkffzyw v0.263.0 "two_busy" test_two_busy_answers.py
(cd "$RUNNER_TEMP/bkffzyw-v0.265.0" && PYTHONPATH=src timeout 600 python -m pytest -q -rsA -p no:cacheprovider tests/test_two_busy_answers.py tests/test_arrived_upload_waits.py -k 'two_busy or busy_save or refused_hold' 2>&1 | grep -E 'ANSWER|SKIP|FAILED|passed|failed' | cut -c1-600 | tail -20)
exit 0
