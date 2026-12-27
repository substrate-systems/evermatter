export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) M=native/read-engine/Cargo.toml S=native/read-engine/src; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1 LEFT=0
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo --version && cargo build --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -20 $T/build.txt; echo "NO ENGINE"; exit 1; }
# mutant NAME FILE FROM TO TESTS...: the rule changed in one place must make one of these tests fail.
mutant() {
  local name=$1 file=$S/$2 from=$3 to=$4; shift 4; cp "$file" $T/kept.rs
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then
    TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q -x --timeout=900 --tb=short -rf -n 3 "$@" > $T/out.txt 2>&1
    local code=$?
    if [[ $code = [12] ]] && grep -qaE "^FAILED" $T/out.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/out.txt | cut -c1-260 | sort -u | head -4
    else echo "MUTANT $name: exit $code, NOT CAUGHT, at $SECONDS s"; tail -3 $T/out.txt | cut -c1-300; LEFT=1; fi
  else echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head -12; LEFT=1; fi
  cp $T/kept.rs "$file"
}
L=native/test_page_links_parity.py R=native/test_page_roles_parity.py P=native/test_read_page_parity.py
mutant "a name that two pages share" backlinks.rs "SELECT count(*) = 1" "SELECT count(*) >= 1" $L
mutant "a link of the page to itself" backlinks.rs "source == full || source == below || " "" $L
mutant "the order of the links" backlinks.rs "ORDER BY link.source_path, link.seq" "ORDER BY link.seq, link.source_path" $L
mutant "a page that waits" backlinks.rs "WHERE operation = 'derive'" "WHERE operation = 'none'" $L
mutant "rows of an older build" backlinks.rs "owners < store.link_rows" "owners < 0" $L
mutant "a replaced source that links" backlinks.rs " || silence.covers(&link.source)" "" $R
mutant "a linking page that the door does not decide" read.rs "if !records.contains(&record) {" "if false {" $L
mutant "links beside the frontmatter" read.rs "if links && matches!(part, Part::Header | Part::Unit(_)) {" "if false {" $P
mutant "an unnamed file with a full name" backlinks.rs "coalesce(page.revision, 0)" "page.revision" $L
mutant "a target named twice" backlinks.rs "!target.is_empty() && named.insert(target)" "!target.is_empty() && (named.insert(target) || true)" $L
if [ $LEFT = 0 ]; then echo "ALL MUTANTS CAUGHT"; else echo "SOME MUTANTS LEFT"; exit 1; fi
