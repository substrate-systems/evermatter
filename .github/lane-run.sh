set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
timeout 5700 python -m pytest -q -s --tb=short -o timeout=3000 -p no:cacheprovider tests/test_zz_pace.py 2>&1 | cut -c1-260 | tail -900
exit ${PIPESTATUS[0]}
