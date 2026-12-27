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
L=native/test_page_links_parity.py R=native/test_page_roles_parity.py P=native/test_search_parity.py
Q="native/test_query_records_parity.py -k statement"
# The unchanged code first: a test that is red without a mutant would make each mutant look caught.
TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=900 --tb=short -rf -n 3 $Q > $T/control.txt 2>&1; code=$?
echo "CONTROL exit $code, at $SECONDS s"; grep -aE "^FAILED|^E  | passed| failed" $T/control.txt | cut -c1-400 | head -20
[ $code = 0 ] || { echo "RED WITHOUT A MUTANT: THE RUN ENDS HERE"; exit 1; }
mutant "a table that no statement may read" sandbox.rs '            _ => false,
        };' '            _ => true,
        };' $Q
mutant "a function that is not on the list" sandbox.rs "functions.contains(&function_name.to_ascii_lowercase())" "!function_name.is_empty()" $Q
mutant "a schema table" sandbox.rs '&& !name.starts_with("sqlite_")' "" $Q
mutant "a table without a column that it reads" sandbox.rs "if reads.iter().any(|read| unread.contains(read)) {" "if false {" $Q
mutant "an inherited descriptor" sandbox.rs "unsafe { libc::close(descriptor) };" "let _ = descriptor;" $Q
mutant "the limit of the processor time" sandbox.rs "(libc::RLIMIT_CPU, cpu_seconds)," "" $Q
mutant "the end of the process" sandbox.rs "let _ = self.process.kill();" "" $Q
mutant "the time of the read" sandbox.rs "if let Some(reason) = self.control.stop_reason() {" "if let Some(reason) = None::<Reason> {" $Q
mutant "the most rows" sandbox.rs "shown.len() == run.most_rows" "shown.len() > run.most_rows" $Q
mutant "the bytes of a cut result" sandbox.rs "values.spaced_bytes() + 2" "values.spaced_bytes() + 1" $Q
if [ $LEFT = 0 ]; then echo "ALL MUTANTS CAUGHT"; else echo "SOME MUTANTS LEFT"; exit 1; fi
