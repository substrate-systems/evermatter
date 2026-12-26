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
sed -i '/from cell_memory_profile import/s/$/, read_smaps_rollup/; /print("peak_bytes"/i\                print("end_rss", (read_smaps_rollup(process.pid) or {}).get("rss_bytes"))' scripts/cell_latency.py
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
end=$((SECONDS+4320))
run_set() {
  local mode=$1
  shift
  local log="$W/$mode.log"
  local rc=0
  "${launcher[@]}" python -u scripts/cell_latency.py "${profile[@]}" --samples 200 --mode "$mode" --seconds "$((end-SECONDS))" "$@" >"$log" 2>&1 || rc=$?
  echo "MODE $mode exit $rc"
  awk '/^(profile|control|unexpected|file\/|store\/|mode\/)/ {print;next}
       /^start / {first=($4==0);if(first)print}
       /^(cold|searchable) / && first {print}
       /^end_rss/ {rss=$2}
       /^peak_bytes/ {if($2>peak)peak=$2;last=rss;if(first)print "rss",rss,$0}
       / slow / && $1 ~ /^(4000|500)\/0$/ {print substr($0,1,160)}
       END {print "peak and last end",peak,last}' "$log"
  if [ "$rc" != 0 ]; then tail -c 1700 "$log"; fi
  return "$rc"
}
run_set file --control || exit 1
if [ $((end-SECONDS)) -gt 120 ]; then run_set store; else echo 'Store not run, no time'; fi
