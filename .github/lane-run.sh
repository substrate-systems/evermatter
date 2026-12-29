set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
b=0
for n in 1 2; do python -m pytest -q -rfE --tb=short -n 4 -o timeout=600 -p no:cacheprovider tests/test_write_intake_page_identity.py >> /tmp/t.txt 2>&1 || b=1; done
uvx ruff@0.14.0 check tests/test_write_intake_page_identity.py
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400; [ $b = 0 ] || tail -300 /tmp/t.txt | cut -c1-300
exit $b
