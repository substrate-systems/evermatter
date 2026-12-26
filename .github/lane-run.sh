cd "$W"
export HUB_STOP=100 EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
failed=0
measure() {
  local arm=$1 pages=$2 links=$3; shift 3
  echo "ARM $arm $pages $links $*"
  env "$@" HUB_PAGES=$pages HUB_LINKS=$links HUB_OUT="$T/hold-$arm-$pages.txt" \
    python -m pytest -p no:randomly -p no:xdist -p no:cacheprovider -q tests/test_boundary_hold_probe.py --timeout 5000 \
    --basetemp "$T/tmp-$arm-$pages" > "$T/log-$arm-$pages.txt" 2>&1 || failed=1
  grep -a HOLD "$T/hold-$arm-$pages.txt" | cut -c10-1700
  tail -3 "$T/log-$arm-$pages.txt" | cut -c1-240
  rm -rf "$T/tmp-$arm-$pages"
}
measure plain 20000 10000 HUB_X=1
measure served 20000 10000 HUB_SWITCH_MS=1
measure alone 20000 10000 HUB_NOREADER=1
measure sampled 20000 10000 HUB_SWITCH_MS=1 HUB_SAMPLE=1
measure plain 300 150 HUB_X=1
measure served 300 150 HUB_SWITCH_MS=1
exit $failed
