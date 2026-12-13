#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077

usage() {
  echo "usage: ansible_with_sops.sh --inventory PATH --vars FILE [--vars FILE ...] [--playbook PATH --config PATH] [--k3s-etcd-restore] [--k3s-flannel-backend-change] [-- [--check] [--limit PATTERN]]" >&2
}

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repo_root="$(cd -- "${script_dir}/../.." && pwd -P)"
sops_bin="${SOPS_BIN:-sops}"
ansible_playbook_bin="${ANSIBLE_PLAYBOOK_BIN:-ansible-playbook}"
# Same rule as operator_settings.py, which shell cannot import; the EXOMEM_ name goes when task 5.1 of rename-agent-surfaces-to-evermatter removes the old names.
if [[ -n "${EVERMATTER_SECRET_TMPFS_DIR:-}" && -n "${EXOMEM_SECRET_TMPFS_DIR:-}" && "${EVERMATTER_SECRET_TMPFS_DIR}" != "${EXOMEM_SECRET_TMPFS_DIR}" ]]; then
  echo "EVERMATTER_SECRET_TMPFS_DIR and EXOMEM_SECRET_TMPFS_DIR are both set to different values: unset one of them" >&2
  exit 2
fi
# Choose the variable once: the path and the error both come from it.
tmpfs_variable=EVERMATTER_SECRET_TMPFS_DIR
if [[ -z "${EVERMATTER_SECRET_TMPFS_DIR:-}" && -n "${EXOMEM_SECRET_TMPFS_DIR:-}" ]]; then tmpfs_variable=EXOMEM_SECRET_TMPFS_DIR; fi
tmpfs_root="${!tmpfs_variable:-${XDG_RUNTIME_DIR:-}}"
inventory=""
playbook="${repo_root}/infra/ansible/site.yml"
ansible_config="${repo_root}/infra/ansible/ansible.cfg"
encrypted_vars=()
ansible_args=()
k3s_etcd_restore=false
k3s_flannel_backend_change=false

while (($# > 0)); do
  case "$1" in
    --inventory)
      (($# >= 2)) || { usage; exit 2; }
      inventory="$2"
      shift 2
      ;;
    --vars)
      (($# >= 2)) || { usage; exit 2; }
      encrypted_vars+=("$2")
      shift 2
      ;;
    --playbook)
      (($# >= 2)) || { usage; exit 2; }
      playbook="$2"
      shift 2
      ;;
    --config)
      (($# >= 2)) || { usage; exit 2; }
      ansible_config="$2"
      shift 2
      ;;
    --k3s-etcd-restore)
      k3s_etcd_restore=true
      shift
      ;;
    --k3s-flannel-backend-change)
      k3s_flannel_backend_change=true
      shift
      ;;
    --)
      shift
      ansible_args=("$@")
      break
      ;;
    *)
      usage
      exit 2
      ;;
  esac
done

# An allowlist of what the runbooks pass. Do not refuse extra vars by name:
# Ansible also takes them bundled (`-ve`) and abbreviated (`--ex`).
# The pattern must name a host: Ansible reads a file for `@FILE`, and runs on
# every host for a blank pattern.
index=0
while ((index < ${#ansible_args[@]})); do
  pattern=""
  consumed=1
  case "${ansible_args[index]}" in
    --check) pattern=all ;;
    --limit=*) pattern="${ansible_args[index]#--limit=}" ;;
    --limit)
      pattern="${ansible_args[index + 1]:-}"
      consumed=2
      ;;
  esac
  if [[ ! "${pattern}" =~ ^!?[[:alnum:]][[:alnum:]_.,:\&!*-]*$ ]]; then
    echo "Ansible passthrough accepts only --check and --limit PATTERN, where PATTERN names hosts" >&2
    exit 2
  fi
  index=$((index + consumed))
done

if [[ -z "${inventory}" || ! -f "${inventory}" || ! -f "${playbook}" || ! -f "${ansible_config}" || ${#encrypted_vars[@]} -eq 0 ]]; then
  usage
  exit 2
fi
if [[ -z "${tmpfs_root}" || ! -d "${tmpfs_root}" ]]; then
  echo "${tmpfs_variable} or XDG_RUNTIME_DIR must name an existing tmpfs" >&2
  exit 2
fi

tmpfs_root="$(cd -- "${tmpfs_root}" && pwd -P)"
# `findmnt` is util-linux and the hosts this provisions are Linux, but say so
# rather than letting `set -e` abort on `command not found`: that message names
# a shell failure where the real answer is that this host cannot prove where
# the secrets would land, and secrets must not be decrypted on an unproven
# filesystem.
if ! command -v findmnt >/dev/null 2>&1; then
  echo "findmnt is required to prove the secret workspace is tmpfs or ramfs" >&2
  exit 2
fi
filesystem_type="$(findmnt --noheadings --output FSTYPE --target "${tmpfs_root}")"
case "${filesystem_type}" in
  tmpfs | ramfs) ;;
  *)
    echo "secret workspace must be tmpfs or ramfs" >&2
    exit 2
    ;;
esac

secret_dir="$(mktemp -d "${tmpfs_root%/}/exomem-ansible-secrets.XXXXXX")"
cleanup() {
  find "${secret_dir}" -xdev -mindepth 1 -delete 2>/dev/null || true
  rmdir -- "${secret_dir}" 2>/dev/null || true
}
trap cleanup EXIT HUP INT TERM

# The repository's Ansible configuration applies wherever the operator runs
# this from; among other things it keeps module-returned facts from shadowing
# inventory variables.
export ANSIBLE_CONFIG="${ansible_config}"
# An environment variable would outrank the file, so drop the one that could
# switch fact injection back on, and the two that could skip the role's guards.
unset ANSIBLE_INJECT_FACT_VARS ANSIBLE_RUN_TAGS ANSIBLE_SKIP_TAGS

# Ansible writes controller-side temp files (copy content, module payloads
# with their arguments) that carry these secrets; keep them on the same tmpfs.
mkdir -m 0700 -- "${secret_dir}/ansible-local"
export ANSIBLE_LOCAL_TEMP="${secret_dir}/ansible-local"

extra_vars=()
index=0
for encrypted_file in "${encrypted_vars[@]}"; do
  if [[ ! -f "${encrypted_file}" || -L "${encrypted_file}" || "${encrypted_file}" != *.sops.json ]]; then
    echo "encrypted Ansible vars input is missing or unsafe" >&2
    exit 2
  fi
  decrypted_file="${secret_dir}/vars-${index}.json"
  if ! "${sops_bin}" decrypt \
    --input-type json \
    --output-type json \
    --output "${decrypted_file}" \
    "${encrypted_file}" >/dev/null 2>&1; then
    echo "SOPS Ansible vars decryption failed" >&2
    exit 2
  fi
  chmod 0600 "${decrypted_file}"
  extra_vars+=(--extra-vars "@${decrypted_file}")
  index=$((index + 1))
done

if [[ "${k3s_etcd_restore}" == true ]]; then
  extra_vars+=(--extra-vars '{"k3s_etcd_restore": true}')
fi
# Only an operator window that changes the flannel backend passes this (k3s role defaults).
if [[ "${k3s_flannel_backend_change}" == true ]]; then
  extra_vars+=(--extra-vars '{"k3s_flannel_backend_change": true}')
fi

# `set -u` plus a bare `${arr[@]}` on an *empty* array is an unbound-variable
# error in bash before 4.4 -- which is the /bin/bash macOS still ships. Without
# the `+` guard this script aborts on argument parsing before it can report any
# of its own refusals, so the operator sees `unbound variable` where the real
# answer is "that directory is not tmpfs".
"${ansible_playbook_bin}" \
  --inventory "${inventory}" \
  "${playbook}" \
  "${extra_vars[@]}" \
  ${ansible_args[@]+"${ansible_args[@]}"}
