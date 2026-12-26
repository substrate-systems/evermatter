# Run the save measurement and print its result packed, so that the last 8,800 bytes of a log hold all of it.
set -u
T=$(mktemp -d)
P="python -m pytest tests/diag_save_after_registry.py -s -x -q -p no:cacheprovider -o timeout=0 --tb=short"
DIAG_PAGES=${DIAG_SMOKE:-300} $P > "$T/smoke" 2>&1; smoke=$?
large=skipped
[ "$smoke" = 0 ] && { DIAG_PAGES=${DIAG_LARGE:-6000} timeout -s INT ${DIAG_CUT:-3600} $P > "$T/large" 2>&1; large=$?; }
touch "$T/large"
python - "$T/large" "$T/smoke" "$large" "$smoke" <<'E'
import base64, lzma, re, sys
large, small = (open(path, errors="replace").read().splitlines() for path in sys.argv[1:3])
def keep(lines, deep, code):
    kept = [l[:400] for l in lines if re.match(r"[ASEXPL] |HOST|BUILT|WARMED|PROJ|DIRECT|FAILED|\d+ (passed|failed)|E  ", l)
            or (l.startswith(".") and len(l) - len(l.lstrip(".")) <= deep)]
    return kept + ([] if code in ("0", "skipped") else ["TAIL", *(l[:300] for l in lines[-60:])])
for deep, drop in ((12, ''), (7, ''), (5, ''), (4, ''), (4, 'P'), (3, 'P'), (2, 'P'), (2, 'PL'), (0, 'PL')):
    text = "\n".join([f"exit {sys.argv[3:]} deep {deep}", *keep(large, deep, sys.argv[3]), "SMALL", *keep(small, min(deep, 5), sys.argv[4])])
    text = "\n".join(l for l in text.splitlines() if not (l[:1] in drop and l[1:2] == " "))
    packed = base64.b85encode(lzma.compress(text.encode(), preset=9 | lzma.PRESET_EXTREME, format=lzma.FORMAT_ALONE)).decode()
    if len(packed) <= 8600:
        break
print(f"\nPACKED {deep} {len(text)} {len(packed)}\n{packed[:8700]}\nEND")
E
[ "$large$smoke" = 00 ]
