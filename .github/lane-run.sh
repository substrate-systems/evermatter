set -euo pipefail
umask 077
cd "$W"
export NIGHT_PROOF_WHEELS="$T/wheels"
mkdir -p "$NIGHT_PROOF_WHEELS"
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
cd "$NIGHT_PROOF_WHEELS"
sha256sum *.whl
for file in *.whl; do echo "WHEEL-BEGIN $file"; base64 -w 200 "$file"; echo "WHEEL-END $file"; done
echo "WHEELS DONE"
