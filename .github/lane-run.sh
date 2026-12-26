cd "$W"
export HUB_CLIENT=1 HUB_STOP=40 EVERMATTER_DISABLE_CLIP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 PYTHONDONTWRITEBYTECODE=1
failed=0
for arm in "300 150" "20000 10000"; do
  set -- $arm
  export HUB_PAGES=$1 HUB_LINKS=$2 HUB_OUT="$T/hold-$1.txt"
  python -m pytest -p no:randomly -p no:xdist -p no:cacheprovider -q tests/test_boundary_hold_probe.py --timeout 3000 --basetemp "$T/tmp-$1" > "$T/log-$1.txt" 2>&1 || failed=1
  echo "ARM $arm"
  grep -a -E "HOLDWIDE|HOLDFN|HOLDAT" "$HUB_OUT" | cut -c1-420 | head -70
  tail -5 "$T/log-$1.txt" | cut -c1-240
done
exit $failed
