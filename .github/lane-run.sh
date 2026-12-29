set -u
cd "$W" || exit 1
cp .github/probe.py tests/test_repeat_probe.py
run() { timeout 700 python -m pytest -q -s -rfE --tb=short -o timeout=600 -p no:cacheprovider tests/test_repeat_probe.py > "$T/p.txt" 2>&1; echo "pytest $?"; grep -E "PROBE|^(FAILED|ERROR|E  )|passed|failed|rror" "$T/p.txt" | cut -c1-700; }
git fetch -q --depth 1 origin de05d919416c0f3045eee469026e207dd7f0af6f && git checkout -q de05d919416c0f3045eee469026e207dd7f0af6f -- src || exit 3
echo "== main source"; run
git fetch -q --depth 1 origin tag v0.265.0 && git rm -rq --cached src && rm -rf src && git checkout -q v0.265.0 -- src || exit 4
echo "== release source"; grep -m1 -n "prove_afresh" -r src || echo "no repair in this source"; run
