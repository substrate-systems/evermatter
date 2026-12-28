#!/bin/bash
# A link whose answering page cannot be found, and the shadow comparison of stored links, each shown with and without its part.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
line=tests/test_vault_store_relationships.py::test_a_link_to_a_replaced_source_says_when_no_page_is_known_to_answer
wrong=0
run() { # name, expected exit, arguments of pytest
  local name=$1 want=$2 got; shift 2
  echo "== $name"
  python -m pytest -q -p no:cacheprovider --timeout 600 "$@" > "$T/out.log" 2>&1; got=$?
  grep -E "^(E  |FAILED|ERROR)|[0-9]+ (passed|failed|error)" "$T/out.log" | cut -c1-230 | tail -25
  [ "$got" = "$want" ] || { echo "ended with $got, $want was expected"; tail -60 "$T/out.log"; wrong=1; }
}
run "the repair" 0 "$line"
git checkout -q HEAD^ -- src/evermatter/unit_edges.py src/evermatter/commands.py src/evermatter/source_corrections.py
run "without the repair" 1 "$line"
git checkout -q HEAD -- src
sed -i 's/^            if not restricted:$/            if True:/' src/evermatter/unit_edges.py
git diff --stat
run "a page read that tells a restricted caller" 1 "$line"
git checkout -q HEAD -- src
run "corrections" 0 -n 4 tests/test_source_corrections.py tests/test_get_links.py tests/test_inbound_index.py
run "stored links" 0 -n 4 tests/test_vault_store_relationships.py
run "shadow, whole file" 0 -n 4 tests/test_read_door_shadow.py
run "shadow, stored links" 0 tests/test_read_door_shadow.py -k stored_links
sed -i 's/^    _at("reply", "served_context_id"): .*/&\n    _at("reply", "stored_links"): "ignored for the proof",\n    _at("reply", "stored_links_unchecked"): "ignored for the proof",/' src/evermatter/reply_volatile.py
git diff --stat
run "shadow, with a judge that ignores the field" 1 tests/test_read_door_shadow.py -k stored_links
git checkout -q HEAD -- src
echo "WRONG $wrong"
exit $wrong
