#!/usr/bin/env bash
# Install the collections of infra/ansible/collections/requirements.yml for a CI check. When Ansible Galaxy does
# not serve them, take the same versions from their GitHub repositories, each at a pinned commit.
set -euo pipefail

requirements=infra/ansible/collections/requirements.yml
if ansible-galaxy collection install -r "${requirements}"; then
  exit 0
fi
echo "Ansible Galaxy did not serve the collections; installing the pinned commits from GitHub." >&2

# collection, repository, version, commit of that version's tag
pins="
community.general community.general 13.2.0 71a3395fa90e854a7465c2bc2c10c12405a803ff
community.library_inventory_filtering_v1 community.library_inventory_filtering 1.1.5 5f70dd8678885157cb186e8b64382a30cab3e12f
community.postgresql community.postgresql 3.3.0 227a875a9bfb627240f82246e7f0ef504838dc69
community.docker community.docker 3.13.10 a2470bc23257ab2004b6a49ae82b84322e2ec355
"
sources=()
while read -r _collection repository _version commit; do
  [[ -n "${commit}" ]] || continue
  sources+=("git+https://github.com/ansible-collections/${repository}.git,${commit}")
done <<<"${pins}"
# Each dependency is in the list, so nothing asks Galaxy again.
ansible-galaxy collection install --offline --no-deps \
  infra/ansible/collections/artifacts/substrate-infrastructure-*.tar.gz "${sources[@]}"
