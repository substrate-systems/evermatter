set -u
cd "$W" || exit 1
b=0
rm -rf src
for v in 0.265.0 0.266.0; do
  timeout 600 uv pip install -q --python "$(command -v python)" --reinstall-package evermatter "evermatter==$v" || { echo "install of $v failed"; exit 3; }
  python -c 'import evermatter, importlib.metadata as m; print("==", m.version("evermatter"), "site-packages" in evermatter.__file__)'
  timeout 1500 python -m pytest -q -rfE --tb=line -n 3 -o timeout=600 -p no:cacheprovider tests/test_kept_save_answers.py tests/test_error_circle.py > /tmp/r.txt 2>&1; rc=$?
  grep -E "^(FAILED|ERROR)|passed|failed|error" /tmp/r.txt | cut -c1-420 | tail -40
  [ $v = 0.266.0 ] && b=$rc
done
exit $b
