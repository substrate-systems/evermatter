set -u; cd "$W"
echo "== default $(cd /; rustc --version); in the repository $(rustc --version)"
echo "== the release's own steps, by the pinned action itself"
bash native/notices.sh native/read-engine > $T/notices.txt 2>&1; echo "notices rc=$?"; ls -la native/read-engine/THIRD-PARTY* 
git clone -q https://github.com/PyO3/maturin-action $T/action && git -C $T/action checkout -q e83996d129638aa358a18fbd1dfb82f0b0fb5d3b
node --version
env 'INPUT_MATURIN-VERSION=v1.15.0' INPUT_COMMAND=build INPUT_TARGET=x86_64-unknown-linux-gnu INPUT_MANYLINUX=2014 \
  'INPUT_ARGS=--release --locked --manifest-path native/read-engine/Cargo.toml --out engine-wheels' \
  node $T/action/dist/index.js > $T/action.txt 2>&1; echo "action rc=$?"
grep -iE 'toolchain|rustc|rust version|Built wheel|error' $T/action.txt | cut -c1-200 | head -30; ls -la engine-wheels
mkdir -p $T/unzip; (cd $T/unzip; unzip -qo $W/engine-wheels/*.whl; find . -name evermatter-read -exec sh -c 'strings -a "$1" | grep -aoE "rustc version [0-9.]+[^)]*|/rustc/[0-9a-f]{12}" | sort | uniq -c' _ {} \;)
uv run --no-project --script native/check_wheel.py native/read-engine engine-wheels/*.whl --target x86_64-unknown-linux-gnu; echo "check_wheel rc=$?"
echo "== what the case tables answer, by compiler"
cat > $T/dump.rs <<'RS'
fn main() {
    eprintln!("{:?}", char::UNICODE_VERSION);
    for c in (0u32..0x110000).filter_map(char::from_u32) {
        let edge = |text: String| text.to_lowercase().contains('ς') as u8;
        println!("{:x} {} {} {}{}{}{}{} {}{}", c as u32, c.to_lowercase(), c.to_uppercase(), c.is_alphanumeric() as u8, c.is_alphabetic() as u8,
            c.is_numeric() as u8, c.is_whitespace() as u8, c.is_control() as u8, edge(format!("aΣ{c}")) , edge(format!("{c}Σ")) + 2 * edge(format!("aΣ{c}a")));
    }
}
RS
cd $T
for v in 1.90.0 1.100.1 1.101.0; do
  rustup toolchain install $v --profile minimal > /dev/null 2>&1
  rustc +$v -O -o dump-$v dump.rs 2>&1 | tail -3; ./dump-$v > tables-$v.txt; wc -l < tables-$v.txt
done
cat > cmp.py <<'PY'
import re, sys
source = open(sys.argv[1]).read()
ages = {}
for version, body in re.findall(r"\(Unicode\((\d+), (\d+, \d+)\), &\[(.*?)\]\)", source, re.S) and [(m[0], m[2]) for m in re.findall(r"\(Unicode\((\d+), (\d+, \d+)\), &\[(.*?)\]\)", source, re.S)]:
    ages.setdefault(int(version), []).extend((int(a, 16), int(b, 16)) for a, b in re.findall(r"\(0x([0-9a-f]+), 0x([0-9a-f]+)\)", body))
newer = [r for version, ranges in ages.items() for r in ranges]
print("ranges by version", {v: len(r) for v, r in ages.items()})
for old, new in (("1.90.0", "1.101.0"), ("1.100.1", "1.101.0")):
    a, b = (open(f"tables-{v}.txt").read().splitlines() for v in (old, new))
    differ = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    known = [(x, y) for x, y in differ if not any(lo <= int(x.split()[0], 16) <= hi for lo, hi in newer)]
    print(old, "to", new, "differ", len(differ), "of characters that 14.0 already had", len(known))
    for pair in known[:40]: print("  ", pair)
    since = {15: 0, 16: 0, 17: 0, 18: 0}
    for x, _ in differ:
        for version, ranges in ages.items():
            since[version] += any(lo <= int(x.split()[0], 16) <= hi for lo, hi in ranges)
    print("   by the version that added the character", since)
PY
python3 cmp.py $W/native/read-engine/src/fold.rs
