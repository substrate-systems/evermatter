cd "$W"
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
uv build --wheel --out-dir $T/dist > $T/build.log 2>&1 || { tail -20 $T/build.log; exit 1; }
uv venv -q --python 3.13 $T/rc && uv pip install -q --python $T/rc/bin/python $T/dist/*.whl markdown-it-py || exit 1
PY=$T/rc/bin/python; V=$($PY -c 'from importlib.metadata import version; print(version("evermatter"))'); cd $T
echo "== installed $V: $($PY -c 'import evermatter,sys; from evermatter.collection_store import capability; print("default on:", "vault-store-default-v1" in capability.RELEASED, "site-packages" in evermatter.__file__)')"
mkdir -p $T/live; N="--never $T/live"; X="$W/scripts/store_mode_rehearsal.py"; export TMPDIR=$T/tmp; mkdir -p $TMPDIR
step(){ n=$1; shift; echo "== $n"; ( while sleep 60; do echo "$n runs $(date +%H:%M)"; done ) & k=$!; timeout 3000 "$@" > $T/$n.log 2>&1; r=$?; kill $k 2>/dev/null; echo "$n rc=$r"; [ $r = 0 ] || tail -c 3500 $T/$n.log; return $r; }
step synth $PY $X synth --vault $T/v1 --scratch $T/s1 --out $T/o1 $N --pages 400 || exit 1
step prepare $PY $X prepare --vault $T/v1 --scratch $T/s2 --out $T/o2 $N --stage-to $T/stage || exit 1
step accept $PY $X accept --vault $T/v1 --state-from $T/stage --scratch $T/s3 --out $T/o3 $N --release-candidate $V --plant-policy --plant-relationships --no-file-watcher; A=$?
echo "== summary"; cut -c1-300 $T/o3/summary.md | head -120
$PY - <<P
import json; r=json.load(open("$T/o3/report.json")); print("== totals"); print(json.dumps(r.get("totals"),indent=1)[:6000])
P
exit $A
