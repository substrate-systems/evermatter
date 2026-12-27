set -u; cd "$W"
M=native/read-engine/Cargo.toml
timed() { local t=$SECONDS name=$1; shift; "$@" > "$T/$name.txt" 2>&1; echo "TIME $name rc=$? $((SECONDS - t)) s"; }
command -v cargo || { echo "no cargo"; exit 9; }
nproc; rustc -V; cargo clippy -V
timed install190 rustup toolchain install 1.90.0 --profile minimal --component clippy
timed install195 rustup toolchain install 1.95.0 --profile minimal --component clippy
cargo fetch --locked --manifest-path $M > /dev/null 2>&1
export CARGO_TARGET_DIR=$T/check
timed check190 cargo +1.90.0 check --locked --all-targets --manifest-path $M; grep -A6 -E '^error|requires rustc' $T/check190.txt | head -9
timed clippy190 cargo +1.90.0 clippy --locked --all-targets --manifest-path $M
timed check195 cargo +1.95.0 check --locked --all-targets --manifest-path $M; grep -A6 -E '^error|requires rustc' $T/check195.txt | head -9
echo "== the state before the repair"
cp native/read-engine/src/read.rs $T/new.rs; sed -i "s/const PAGE_LINKS: &'static str/const PAGE_LINKS: \&str/" native/read-engine/src/read.rs; git diff --stat | tail -1
timed old190 cargo +1.90.0 check --locked --manifest-path $M; grep -A8 -E '^error' $T/old190.txt | head -9
timed oldstable cargo check --locked --manifest-path $M; grep -A8 -E '^(error|warning)' $T/oldstable.txt | head -9
cp $T/new.rs native/read-engine/src/read.rs
echo "== the order of the CI step, each in a fresh target folder"
CARGO_TARGET_DIR=$T/a timed a_test cargo test --locked --manifest-path $M; grep 'test result' $T/a_test.txt
CARGO_TARGET_DIR=$T/b timed b_clippy cargo clippy --locked --all-targets --manifest-path $M
CARGO_TARGET_DIR=$T/b timed b_test cargo test --locked --manifest-path $M
CARGO_TARGET_DIR=$T/b timed b_check190 cargo +1.90.0 check --locked --manifest-path $M
CARGO_TARGET_DIR=$T/c timed c_clippy190 cargo +1.90.0 clippy --locked --all-targets --manifest-path $M
CARGO_TARGET_DIR=$T/c timed c_test cargo test --locked --manifest-path $M
echo "== default lints"
cat > $T/count.py <<'PY'
"""count.py BINS.json ALL.json [pack]: findings by lint, product+test, and where the product ones are."""
import base64, json, lzma, sys
from collections import defaultdict


def rows(name):
    out = set()
    for line in open(name):
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("reason") != "compiler-message":
            continue
        m = m["message"]
        code = (m.get("code") or {}).get("code")
        spans = [s for s in m["spans"] if s["is_primary"]]
        if not code or not spans:
            continue
        s = spans[0]
        while s.get("expansion") and not s["file_name"].startswith("src") and "read-engine" not in s["file_name"]:
            s = s["expansion"]["span"]
        out.add((code, s["file_name"].split("src/")[-1], s["line_start"], s["column_start"]))
    return out


bins, every = rows(sys.argv[1]), rows(sys.argv[2])
groups = defaultdict(list)
for key in bins | every:
    groups[key[0]].append(key)
packed = {}
for code, found in sorted(groups.items(), key=lambda g: -len(g[1])):
    product = sorted(k for k in found if k in bins)
    print(f"{code.removeprefix('clippy::')} {len(product)}+{len(found) - len(product)}", end="; ")
    if len(product) <= 700:
        files = packed[code] = defaultdict(list)
        for _, file, line, _ in product:
            files[file].append(line - (sum(files[file])))
print()
if len(sys.argv) > 3:
    raw = json.dumps(packed, separators=(",", ":")).encode()
    print("PACKED", base64.b85encode(lzma.compress(raw, format=lzma.FORMAT_ALONE, preset=9)).decode())
PY
cargo clippy --locked --bins --manifest-path $M --message-format=json > $T/d1.json 2>/dev/null
cargo clippy --locked --all-targets --manifest-path $M --message-format=json > $T/d2.json 2>/dev/null
python $T/count.py $T/d1.json $T/d2.json
timed script190 bash native/lint.sh; grep -A6 -E "^(error|warning)" $T/script190.txt | head -30
echo "== candidates"
C=
for l in cast_possible_truncation cast_possible_wrap cast_sign_loss cast_precision_loss cast_lossless significant_drop_in_scrutinee significant_drop_tightening unwrap_used expect_used indexing_slicing string_slice get_unwrap undocumented_unsafe_blocks unnecessary_safety_comment multiple_unsafe_ops_per_block redundant_clone needless_collect implicit_clone cloned_instead_of_copied needless_pass_by_value assigning_clones iter_over_hash_type arithmetic_side_effects float_cmp let_underscore_must_use map_err_ignore dbg_macro todo unimplemented panic unreachable mem_forget exit unchecked_time_subtraction inefficient_to_string format_push_string large_stack_arrays unused_result_ok infinite_loop format_collect or_fun_call set_contains_or_insert lossy_float_literal allow_attributes_without_reason mutex_integer iter_with_drain same_functions_in_if_condition; do C="$C -W clippy::$l"; done
C="$C -W unsafe_op_in_unsafe_fn -W unused_qualifications -W let_underscore_drop"
cargo clippy --locked --bins --manifest-path $M --message-format=json -- $C > $T/c1.json 2> $T/c1.err; tail -2 $T/c1.err
cargo clippy --locked --all-targets --manifest-path $M --message-format=json -- $C > $T/c2.json 2>/dev/null
python $T/count.py $T/c1.json $T/c2.json all
echo DONE
