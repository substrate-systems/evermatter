set -eu
uname -sm
nproc
command -v docker && docker version --format "{{.Server.Version}}" || echo no-docker
taskset -pc $$
python -V
grep MemTotal /proc/meminfo
cat /proc/self/cgroup
for f in /sys/fs/cgroup/{cpu.max,memory.max}; do if test -r "$f"; then cat "$f"; fi; done
uv sync --frozen --extra embeddings-onnx -q
unset EVERMATTER_DISABLE_EMBEDDINGS EVERMATTER_DISABLE_MEDIA_EXTRACTION
export HF_HOME="$W/models" EVERMATTER_RECALL_MODEL=BAAI/bge-m3 EVERMATTER_EMBED_BACKEND=onnx
profile=()
if timeout 210 python -c "from evermatter.embedding_backend import load_encoder; print(load_encoder('BAAI/bge-m3').encode(['first load'],batch_size=1).shape)" >"$W/encoder" 2>&1 &&
   HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 python -c "from evermatter.embedding_backend import load_encoder; assert load_encoder('BAAI/bge-m3').encode(['offline'],batch_size=1).shape == (1,1024)"
then echo 'BGE-M3 offline check passed'
else
  tail -c 460 "$W/encoder"
  echo 'Lexical profile only'
  profile=(--lexical)
fi
launcher=()
group=/sys/fs/cgroup
if test -w "$group" && grep -qw memory "$group/cgroup.subtree_control" && mkdir "$group/bench-$$"; then
  group="$group/bench-$$"
  echo 3221225472 > "$group/memory.max"
  echo $$ > "$group/cgroup.procs"
  cat "$group/memory.max"
  echo 'Capped including client'
elif command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G true 2>/dev/null; then
  echo 'Capped including client'
  launcher=(systemd-run --user --scope -p MemoryMax=3G)
elif sudo -n systemd-run -q --scope -p MemoryMax=3G true 2>/dev/null; then
  echo 'Capped including client'
  launcher=(sudo -nE systemd-run -q --scope -p MemoryMax=3G -p MemorySwapMax=0 --uid="$(id -u)" --gid="$(id -g)" env "PATH=$PATH" "HOME=$HOME")
else echo 'No delegated cap'
fi
# The large vault first: two starts, then the settled conversations. Then only the starts of the smaller ones.
rc=0
"${launcher[@]}" python -u scripts/cell_latency.py "${profile[@]}" --arrival --mode store --sizes 4000 --samples 200 --seconds 3300 2>&1 || rc=$?
echo "LARGE exit $rc"
"${launcher[@]}" python -u scripts/cell_latency.py "${profile[@]}" --arrival --mode store --sizes 2000 1000 500 50 --samples 0 2>&1 || rc=$?
echo "SMALL exit $rc"
exit "$rc"
