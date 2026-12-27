set -u; cd "$W"
timed() { local t=$SECONDS name=$1; shift; "$@" > "$T/$name.txt" 2>&1; echo "TIME $name rc=$? $((SECONDS - t)) s"; }
P=$PWD/.venv/bin/python M=native/read-engine/Cargo.toml
export CARGO_TARGET_DIR=$PWD/native-target
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
uv sync --frozen --extra embeddings-onnx > /dev/null 2>&1
uv export --frozen --extra embeddings --no-hashes --no-emit-project > $T/locked.txt 2>/dev/null
uv pip install --python .venv/bin/python onnx --constraints $T/locked.txt > /dev/null 2>&1
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_READ_ENGINE_DEBUG_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
short() {  # the three jobs of a pull request that changes no engine test, one after the other
  timed $1_release cargo build --release --locked --manifest-path $M; timed $1_debug cargo build --locked --manifest-path $M
  for part in "pages and searches" recalls doors; do
    n=$1_${part%% *}
    timed $n $P native/run_tests.py "$part" --pull-request
    grep -E '^FAILED|^ERROR| passed| failed|every test|modules and tests' $T/$n.txt | cut -c1-230 | head -25
  done
}
echo "== the short tier on the engine as it is"
short clean
echo "== planted: the engine takes no notice of an access file that hides a page"
sed -i 's/^    vault\.access\.inert()$/    Ok(())/' native/read-engine/src/read.rs
git diff --stat; git diff -U0 native/read-engine/src | grep '^[+-] '
short access
git checkout -q native/read-engine/src
echo "== planted: a link in a recall names a page that the caller may not see"
sed -i 's/^\( *\)Named::Page(page) => withheld |= !self\.seen(&page\.path),$/\1Named::Page(_) => {}/' native/read-engine/src/recall/work/links.rs
git diff --stat; git diff -U0 native/read-engine/src | grep '^[+-] '
short link
