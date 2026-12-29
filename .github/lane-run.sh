set -u
cd "$W" || exit 1
b=0
T="tests/test_kept_save_answers.py"
echo "== new source"
timeout 900 python -m pytest -q -rfE --tb=long -n 3 -o timeout=600 -p no:cacheprovider $T > /tmp/a.txt 2>&1 || b=1
tail -120 /tmp/a.txt | cut -c1-400
echo "== the same tests on main's source"
git fetch -q --depth 1 origin de05d919416c0f3045eee469026e207dd7f0af6f && cp -r src /tmp/newsrc && git checkout -q de05d919416c0f3045eee469026e207dd7f0af6f -- src && { timeout 900 python -m pytest -q -rfE --tb=short -n 3 -o timeout=600 -p no:cacheprovider $T > /tmp/o.txt 2>&1; grep -E "^(FAILED|ERROR|E  )|passed|failed" /tmp/o.txt | cut -c1-500; }
rm -rf src && cp -r /tmp/newsrc src
exit $b
