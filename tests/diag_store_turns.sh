# Run the measurement and print its result packed, so that the last 8,800 bytes of a log hold all of it.
set -u
T=$(mktemp -d)
P="python -m pytest tests/diag_store_turns.py -s -x -q -p no:cacheprovider -o timeout=0 --tb=short"
fail() { echo "FAILED $1"; grep -vE '^[K.P]' "$1" | tail -c 3500; echo; echo "--- last lines"; tail -c 2500 "$1"; exit 1; }
DIAG_PAGES=300 DIAG_ROUNDS=1 DIAG_LINKERS=70 DIAG_BUSY=1 $P > "$T/smoke" 2>&1 || fail "$T/smoke"
DIAG_PAGES=${DIAG_LARGE:-6000} timeout -s INT ${DIAG_CUT:-3000} $P > "$T/large" 2>&1; large=$?
DIAG_PAGES=${DIAG_SMALL:-1500} DIAG_TREES=0 DIAG_BUSY= timeout -s INT ${DIAG_CUT_SMALL:-900} $P > "$T/small" 2>&1; small=$?
python - "$T/large" "$T/small" "$large" "$small" <<'E'
import base64, lzma, re, sys
large, small = (open(path, errors="replace").read().splitlines() for path in sys.argv[1:3])
keep = lambda lines, deep: [line for line in lines if re.match(r"K |P |HOST|BUILT|WARMED|PROJ|\d|E |FAILED", line)
                            or (line.startswith(".") and len(line) - len(line.lstrip(".")) <= deep)]
for deep in (9, 5, 4, 3, 2, 1, 0):
    text = "\n".join([f"exit {sys.argv[3:]} deep {deep}", *keep(large, deep), "SMALL", *keep(small, 0)])
    packed = base64.b85encode(lzma.compress(text.encode(), preset=9 | lzma.PRESET_EXTREME, format=lzma.FORMAT_ALONE)).decode()
    if len(packed) <= 8600:
        break
print(f"\nPACKED {deep} {len(text)} {len(packed)}\n{packed[:8700]}\nEND")
E
[ "$large$small" = 00 ]
