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
prove zey77ep v0.264.0 "kept_although_the_store_was_held" test_write_no_loss.py
prove a2sgrdh v0.264.0 "disturbs_no_other_thread or counted_only_when or not_walked" test_runtime_heap.py
prove bbpxra7 v0.264.0 "never_refuses_a_correction or reads_no_other_source or beside_many_sources" $(cd "$N/tests"; grep -lE 'def test_(a_card_of_another_page_never_refuses_a_correction|a_correction_reads_no_other_source|a_whole_correction_reads_as_much)' *.py)
prove y4qgmb7 v0.263.0 "busy or refused or resend or again" test_one_step_upload.py test_write_intake_files.py test_write_no_loss_late.py
exit 0
