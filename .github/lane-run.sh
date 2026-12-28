#!/bin/bash
# A line with the name of a moved one, and the look through the waiting pages, each shown with and without its repair.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
file=tests/test_vault_store_relationships.py
moved=$file::test_a_line_with_the_name_of_a_moved_one_says_that_its_links_are_unchecked
once=$file::test_one_request_looks_through_the_waiting_pages_once
own=$file::test_a_kept_look_at_the_waiting_pages_answers_its_own_caller_only
source=$file::test_a_link_to_a_replaced_source_says_when_no_page_is_known_to_answer
wrong=0
run() { # name, expected exit, arguments of pytest
  local name=$1 want=$2 got; shift 2
  echo "== $name"
  python -m pytest -q -p no:cacheprovider --timeout 600 "$@" > "$T/out.log" 2>&1; got=$?
  grep -E "^(E  |FAILED|ERROR)|[0-9]+ (passed|failed|error)" "$T/out.log" | cut -c1-230 | tail -25
  [ "$got" = "$want" ] || { echo "ended with $got, $want was expected"; tail -70 "$T/out.log"; wrong=1; }
}
run "as committed" 0 "$moved" "$once" "$own" "$source"
if [ $wrong = 1 ]; then
  echo "== who looks"
  sed -i 's/^            looks.append(limit)$/            looks.append(limit); __import__("traceback").print_stack(limit=9)/' $file
  python -m pytest -q -s -p no:cacheprovider --timeout 600 "$once" "$own" 2>&1 | grep -E "^  File|passed|failed" | cut -c1-200 | tail -70
  git checkout -q HEAD -- $file
  echo "EXIT EARLY"; exit 1
fi
sed -i '/still names a line that left the page\.$/{N;s/.*/                    assert index is not None/}' src/evermatter/unit_edges.py
git diff -U1
run "moved line, without the repair" 1 "$moved"
git checkout -q HEAD -- src
sed -i 's/^        if rules is not None and key in view.memo:$/        if False:/' src/evermatter/vault_store/read.py
git diff --stat
run "waiting pages, without the kept answer" 1 "$once"
git checkout -q HEAD -- src
sed -i 's/^        key = ("a_visible_page_waits", rules)$/        key = "a_visible_page_waits"/' src/evermatter/vault_store/read.py
git diff --stat
run "waiting pages, one answer for every caller" 1 "$own"
git checkout -q HEAD -- src
sed -i 's/within_request=True, lineage=(),$/within_request=True,/' src/evermatter/governance/egress.py
git diff --stat
run "waiting pages, with the check that a kept verdict needs" 1 "$once"
git checkout -q HEAD -- src
echo "WRONG $wrong"
exit $wrong
