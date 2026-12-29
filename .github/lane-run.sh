set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
timeout 1800 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=600 -p no:cacheprovider tests/test_write_intake_page_identity.py tests/test_write_intake.py tests/test_page_names.py > /tmp/t.txt 2>&1; b=$?
for n in 1 2 3; do python -m pytest -q -rfE --tb=short -n 4 -o timeout=600 -p no:cacheprovider tests/test_write_intake_page_identity.py >> /tmp/t.txt 2>&1 || b=1; done
python -m pip install -q ruff >/dev/null 2>&1; python -m ruff check src/evermatter/write_intake*.py src/evermatter/page_names.py src/evermatter/writer_lease.py tests/test_write_intake_page_identity.py tests/test_vault_store_served.py | tail -20
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400; [ $b = 0 ] || tail -300 /tmp/t.txt | cut -c1-300
exit $b
