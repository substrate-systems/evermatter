set -u; cd "$W"
M=native/read-engine/Cargo.toml
timed() { local t=$SECONDS name=$1; shift; "$@" > "$T/$name.txt" 2>&1; echo "TIME $name rc=$? $((SECONDS - t)) s"; }
warned() { grep -oE '^(error|warning): .*' "$T/$1.txt" | sort | uniq -c | sort -rn | head -40; }
rustc -V; cargo clippy -V
export CARGO_TARGET_DIR=$T/target
echo "== clean tree, the order of the CI step"
timed lint bash native/lint.sh; warned lint
timed test cargo test --locked --manifest-path $M; grep 'test result' "$T/test.txt"
echo "== plain clippy with the newest compiler"
timed plain cargo clippy --locked --all-targets --manifest-path $M; warned plain
echo "== one planted fault for each lint"
cp native/read-engine/src/sha256.rs "$T/kept.rs"
plant() {
  cp "$T/kept.rs" native/read-engine/src/sha256.rs
  { echo '#[allow(dead_code)]'; cat; } >> native/read-engine/src/sha256.rs
  timed "red_$1" bash native/lint.sh
  grep -E "^error|clippy::$1|rust-clippy/.*#$1" "$T/red_$1.txt" | head -4
}
plant unwrap_used <<< 'fn planted(text: &str) -> u32 { text.parse().unwrap() }'
plant panic <<< 'fn planted() { panic!("planted") }'
plant undocumented_unsafe_blocks <<< 'fn planted() -> u32 { unsafe { libc::geteuid() } }'
plant significant_drop_in_scrutinee <<< 'fn planted(held: &std::sync::Mutex<Vec<u32>>) -> usize { match held.lock().map_or(0, |held| held.len()) { 0 => 1, _ => 2 } + match held.lock().unwrap_or_else(|e| e.into_inner()).len() { 0 => held.lock().map_or(0, |held| held.len()), n => n } }'
plant redundant_clone <<< 'fn planted() -> String { let text = String::from("a"); text.clone() }'
plant dbg_macro <<< 'fn planted() -> u32 { dbg!(1) }'
plant todo <<< 'fn planted() { todo!() }'
plant unused <<< 'fn planted_and_used() { let left = 1; }'
cp "$T/kept.rs" native/read-engine/src/sha256.rs
echo "== without the lifetime that the declared compiler asks for"
sed -i "s/const PAGE_LINKS: &'static str/const PAGE_LINKS: \&str/" native/read-engine/src/read.rs
timed red_lifetime bash native/lint.sh; grep -A3 '^error' "$T/red_lifetime.txt" | head -8
echo DONE
