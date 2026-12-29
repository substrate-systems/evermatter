set -u
cd "$W" || exit 1
OLD=2d1ed32f9344bf4cddf6d87a6a0cfd8266bfc9c2
git fetch -q --depth 1 origin $OLD && git worktree add -q --detach "$RUNNER_TEMP/old" $OLD || exit 3
cp tests/test_error_circle.py "$RUNNER_TEMP/old/tests/"
for d in "$RUNNER_TEMP/old" "$W"; do
for t in $(grep -oE '^def test_[a-z_]+' tests/test_error_circle.py | cut -c5-); do echo "== $t on $d"
( cd "$d"; ulimit -v 6000000; PYTHONPATH="$d/src" timeout 200 python -m pytest -q -rfE --tb=short -p no:cacheprovider tests/test_error_circle.py -k "$t" > /tmp/o.txt 2>&1; echo "pytest exit $?"; tail -40 /tmp/o.txt | cut -c1-300 ); done; done
exit 0
