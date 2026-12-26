cd "$W"
export HUB_STOP=100 EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
failed=0
measure() {
  local arm=$1 pages=$2 links=$3; shift 3
  echo "ARM $arm $pages $links $*"
  env "$@" HUB_PAGES=$pages HUB_LINKS=$links HUB_OUT="$T/hold-$arm-$pages.txt" \
    python -m pytest -p no:randomly -p no:xdist -p no:cacheprovider -q tests/test_boundary_hold_probe.py --timeout 5000 \
    --basetemp "$T/tmp-$arm-$pages" > "$T/log-$arm-$pages.txt" 2>&1 || failed=1
  grep -aE "HOLD|SLOW" "$T/hold-$arm-$pages.txt" | cut -c10-1700
  tail -3 "$T/log-$arm-$pages.txt" | cut -c1-240
  rm -rf "$T/tmp-$arm-$pages"
}



part() {
  echo "ARM part $1"
  HUB_OUT="$T/part-$1.txt" python -m pytest -p no:randomly -p no:xdist -p no:cacheprovider -q tests/test_hub_part_probe.py --timeout 5000 \
    --basetemp "$T/tmp-part-$1" > "$T/log-part-$1.txt" 2>&1 || failed=1
  grep -a PART "$T/part-$1.txt" | cut -c1-1200
  grep -aE "^E  |passed|failed" "$T/log-part-$1.txt" | tail -4 | cut -c1-300
  rm -rf "$T/tmp-part-$1"
}
part one
measure slow 20000 10000 HUB_SAMPLE=1 HUB_SLOW=1
part two
exit $failed
