#!/bin/bash
# The limits of one look at the waiting saves, each shown with and without its repair.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
file=tests/test_vault_store_relationships.py
newest=$file::test_the_newest_waiting_save_is_told_of_beside_more_withheld_ones_than_one_look_takes
ends=$file::test_a_look_at_the_waiting_saves_ends_after_the_newest_ones_and_says_nothing
time=$file::test_a_look_at_the_waiting_saves_ends_with_the_time_of_the_request
plan=$file::test_the_newest_waiting_saves_come_from_an_index_without_a_sort
once=$file::test_one_request_looks_through_the_waiting_pages_once
told=$file::test_a_waiting_save_that_the_caller_may_see_is_told_with_no_trace_of_a_withheld_one
read=src/evermatter/vault_store/read.py
queue=src/evermatter/vault_store/derivation.py
wrong=0
run() { # name, expected exit, arguments of pytest
  local name=$1 want=$2 got; shift 2
  echo "== $name"
  python -m pytest -q -p no:cacheprovider --timeout 600 "$@" > "$T/out.log" 2>&1; got=$?
  grep -E "^(E  |FAILED|ERROR)|[0-9]+ (passed|failed|error)" "$T/out.log" | cut -c1-230 | tail -25
  [ "$got" = "$want" ] || { echo "ended with $got, $want was expected"; tail -70 "$T/out.log"; wrong=1; }
}
broken() { # name, file, sed expression, tests that must be red
  local name=$1 changed=$2 expression=$3; shift 3
  sed -i "$expression" "$changed"
  git diff --quiet -- "$changed" && { echo "== $name: NOTHING CHANGED"; wrong=1; return; }
  git diff -U0 -- "$changed" | grep -E "^[-+] "
  run "$name" 1 "$@"
  git checkout -q HEAD -- src
}
run "as committed" 0 "$newest" "$ends" "$time" "$plan" "$once" "$told"
broken "the whole queue again" $read 's/limit=_WAITING_PAGES)/limit=1 << 40)/' "$ends"
broken "by path instead of newest first, newest save" $queue 's/ORDER BY q.revision DESC, q.rowid DESC/ORDER BY q.path/' "$newest"
broken "by path instead of newest first, plan" $queue 's/ORDER BY q.revision DESC, q.rowid DESC/ORDER BY q.path/' "$plan"
broken "a sort of the queue" $queue 's/ORDER BY q.revision DESC, q.rowid DESC/ORDER BY q.queued_at DESC/' "$plan"
broken "no look at the clock" $read 's/if found or (budget is not None and budget.remaining() <= 0):/if found:/' "$time"
broken "the cut recorded on the budget" $read 's/(budget is not None and budget.remaining() <= 0)/request_budget.cut_at_deadline("waiting")/' "$time"
broken "the answer not kept" $read 's/^        if rules is not None and key in view.memo:$/        if False:/' "$once"
run "the whole file" 0 -n 4 "$file"
echo "WRONG $wrong"
exit $wrong
