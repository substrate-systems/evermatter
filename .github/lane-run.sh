set -u
cd "$W" || exit 1
cp .github/probe.py tests/test_repeat_probe.py
run() { timeout 1200 python -m pytest -q -s -rfE --tb=short -o timeout=600 -p no:cacheprovider tests/test_repeat_probe.py > /tmp/p.txt 2>&1; grep -E "PROBE|^(FAILED|ERROR|E  )|passed|failed" /tmp/p.txt | cut -c1-1500; }
echo "== repaired source"; run
git fetch -q --depth 1 origin de05d919416c0f3045eee469026e207dd7f0af6f && git checkout -q de05d919416c0f3045eee469026e207dd7f0af6f -- src || exit 3
echo "== main's source"; run
