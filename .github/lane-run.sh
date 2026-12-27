cd "$W"
source infra/tool-versions.env
python -m venv $T/ans && $T/ans/bin/pip -q install "ansible-core==${ANSIBLE_CORE_VERSION}" 2>&1 | tail -2
export PATH="$T/ans/bin:$PATH"
want() { for x in "community.general $COMMUNITY_GENERAL_VERSION" "community.library_inventory_filtering_v1 $COMMUNITY_LIBRARY_INVENTORY_FILTERING_VERSION" "community.postgresql $COMMUNITY_POSTGRESQL_VERSION" "community.docker $COMMUNITY_DOCKER_VERSION"; do set -- $x; ansible-galaxy collection list $1 2>/dev/null | grep -q "$1 *$2" && echo "== $1 $2 passed" || echo "== $1 $2 FAILED"; done; ansible-galaxy collection list 2>/dev/null | grep -i substrate; }
echo "== without Galaxy"; time ANSIBLE_GALAXY_SERVER=https://127.0.0.1:9 bash scripts/ci-install-ansible-collections.sh > $T/g.log 2>&1; echo "== exit $?"; tail -12 $T/g.log; want
rm -rf ~/.ansible/collections
echo "== as in the check"; bash scripts/ci-install-ansible-collections.sh > $T/h.log 2>&1; echo "== exit $?"; grep -E "HTTP Code|did not serve|ERROR" $T/h.log | head -4; want
python -m pytest -q -p no:xdist --timeout 300 --basetemp /tmp/nv tests/test_hosted_platform_operations.py -k "static_security_gate or github_fallback" 2>&1 | tail -4
