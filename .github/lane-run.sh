#!/bin/bash
# The tests beside the engine's code, as committed and with one part taken away at a time.
set -u
cd "$W"
export TMPDIR=$T CARGO_TARGET_DIR=$T/target
crate=native/read-engine/Cargo.toml file=native/read-engine/src/stored_links.rs wrong=0
echo "== all tests"
cargo test --locked --manifest-path $crate > "$T/rust.log" 2>&1 || { wrong=1; tail -60 "$T/rust.log"; }
grep -E "^(error|test result)|panicked|FAILED" "$T/rust.log" | cut -c1-200
rust() { # expected exit
  cargo test --locked --manifest-path $crate stored_links > "$T/rust.log" 2>&1; local got=$?
  grep -E "^(error|test stored_links|test result)|panicked" "$T/rust.log" | grep -v " 0 passed; 0 failed" | cut -c1-200
  [ "$got" = "$1" ] && ! grep -q "^error\[" "$T/rust.log" || { echo "ended with $got, $1 was expected"; tail -40 "$T/rust.log"; wrong=1; }
}
change() { # name, old, new
  echo "== $1"
  grep -qF -- "$2" "$file" || { echo "text not found"; wrong=1; return; }
  OLD=$2 NEW=$3 python -c 'import os,sys; p=sys.argv[1]; s=open(p).read(); open(p,"w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))' "$file"
  git diff -U0 "$file" | grep '^[+-] '
  rust 101
  git checkout -q -- "$file"
}
echo "== as committed"; rust 0
change "a direction whose time is over gives the links it has" "self.in_time()?;" "if self.reader.control.part_over() { break }"
change "a statement that ends with the request is no refusal" "Some(reason) => Stop::Refuse(reason)," "Some(_) => Stop::Unread,"
change "a statement that cannot use the index" "AS r ON r.target_unit_id = t.id" "AS r ON +r.target_unit_id = t.id"
change "a page that no link touches is looked at further" "if !touched(reader, &near)? {" "if false {"
echo "WRONG $wrong"
exit $wrong
