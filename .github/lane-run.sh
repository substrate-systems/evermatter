set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
timeout 2400 python -m pytest -q -s --tb=short -o timeout=2300 -p no:cacheprovider tests/test_zz_listing.py 2>&1 | cut -c1-240 | tail -480; exit ${PIPESTATUS[0]}
