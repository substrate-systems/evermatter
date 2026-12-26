set -euo pipefail
umask 077
cd "$W"
export PYTHONDONTWRITEBYTECODE=1
bundle="$W/scripts/night-proof"
mkdir -p "$T"/{wheels,fixtures,bin}
export NIGHT_PROOF_WHEELS="$T/wheels"
export NIGHT_SNAPSHOT_ROOT="$T/fixtures"
export NIGHT_HARNESS="$T/bin/harness"
export NIGHT_GO="$T/go"
export NIGHT_DISK_FLOOR_MIB=0
export NIGHT_PREPARE_RESERVE_MIB=512 NIGHT_PIECE_RESERVE_MIB=256
export NIGHT_COUNT_BASELINE="$bundle/count-before.py"
printf 'GO for this invented runner fixture\n' > "$NIGHT_GO"
cat > "$NIGHT_HARNESS" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 = resources ]]
case "$2" in
  admit) exit 0 ;;
  run)
    shift 2
    while [[ $# -gt 0 && $1 != -- ]]; do shift; done
    shift
    exec "$@"
    ;;
  *) exit 2 ;;
esac
SH
chmod 700 "$NIGHT_HARNESS"
if sysctl -n kernel.apparmor_restrict_unprivileged_userns >/dev/null 2>&1; then
  sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
fi
if sysctl -n kernel.unprivileged_userns_clone >/dev/null 2>&1; then
  sudo sysctl -w kernel.unprivileged_userns_clone=1
fi
unshare --user --map-root-user --mount --pid --net --fork --mount-proc true
echo "NAMESPACE Ubuntu permits the replay namespace"

version=$(python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
target=x86_64-unknown-linux-gnu
uv python install 3.13
# Build the Python distribution from the public parent with the release's lock export and packaging checks.
python - "$NIGHT_PROOF_WHEELS" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "infra/scripts")
from release_recovery import _build_distributions
_build_distributions("HEAD^", Path(sys.argv[1]), "evermatter", {"evermatter": ["wheel"]})
PY
echo "PYTHON release wheel built"
bash native/notices.sh native/read-engine
maturin=$(python -c 'import tomllib; [req] = tomllib.load(open("native/read-engine/pyproject.toml", "rb"))["build-system"]["requires"]; print("v" + req.removeprefix("maturin=="))')
action=e83996d129638aa358a18fbd1dfb82f0b0fb5d3b
curl -fsSL --retry 3 "https://raw.githubusercontent.com/PyO3/maturin-action/$action/dist/index.js" -o "$T/maturin-action.js"
# Invoke the pinned release action with the same manylinux, target and build arguments.
env INPUT_COMMAND=build INPUT_MANYLINUX=2014 INPUT_SCCACHE=false "INPUT_MATURIN-VERSION=$maturin" "INPUT_TARGET=$target" \
  "INPUT_ARGS=--release --locked --manifest-path native/read-engine/Cargo.toml --out engine-wheels" \
  node "$T/maturin-action.js"
mv engine-wheels/*.whl "$NIGHT_PROOF_WHEELS/"
engine=("$NIGHT_PROOF_WHEELS"/evermatter_core-*.whl)
[[ ${#engine[@]} = 1 ]]
uv run --no-project --script native/check_wheel.py native/read-engine "${engine[0]}" --target "$target"
echo "RUST release-mode manylinux wheel built and checked"

proof="$T/replay"
cp -R "$bundle" "$proof"
python -IB "$proof/prepare.py" install-proof "$version" "$NIGHT_PROOF_WHEELS"
python -B "$proof/fixture.py" "$W" "$proof/release-$version" "$version" "$NIGHT_SNAPSHOT_ROOT"
export NIGHT_REHEARSAL_FIXTURE="$NIGHT_SNAPSHOT_ROOT/intact"
export NIGHT_STATE="$NIGHT_SNAPSHOT_ROOT/missing/state"
export NIGHT_VAULT="$NIGHT_SNAPSHOT_ROOT/missing/vault"
export NIGHT_REQUESTS="$NIGHT_REHEARSAL_FIXTURE/requests.jsonl"
export NIGHT_START_AT='1 minute ago' NIGHT_END_AT='35 minutes' NIGHT_CUTOFF_AT='40 minutes'
"$proof/night.sh" prepare "$version"
python -B "$proof/prove.py" "$version"
