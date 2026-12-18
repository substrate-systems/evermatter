<!-- authority:non-specification -->

# Break-glass recovery

Names that start with `EXOMEM_` in this runbook are secret names, control-plane settings that read only that name, or an earlier shell variable that a step clears on purpose. [Cloud platform deploy](cloud-platform-deploy.md#setting-names) lists them.

## Preconditions

Routine operations are exhausted, two maintainers record approval, and a
content-free incident record names operator, reason, ciphertext version, start
time, intended verification, and cleanup owner. Never copy the offline age
identity to the node, Vercel, Terraform state, or repository.

```bash
set +x
umask 077
export SOPS_AGE_KEY_FILE=/secure/offline/exomem-hosted.agekey
export EVERMATTER_SECRET_TMPFS_DIR="${XDG_RUNTIME_DIR:?tmpfs runtime directory required}"
unset EXOMEM_SECRET_TMPFS_DIR
```

Use the narrowest escrow artifact through a FIFO or `sops exec-file`. The K3s
server-token escrow is versioned independently from its Ansible artifact. Use the
escrow version of the server token that `infra/contracts/active-ansible-selection-v1.json`
selects for `ansible.hosted-node.k3s-server-token.active`.

```bash
sops exec-file infra/secrets/escrow/k3s-server-token.v2.sops.json \
  'python3 -c '\''import json,sys; d=json.load(open(sys.argv[1])); assert set(d)=={"schema_version","secret_name","secret_version","token"}'\'' {}'
```

## Verify

```bash
: "${EVERMATTER_SECRET_TMPFS_DIR:?set EVERMATTER_SECRET_TMPFS_DIR}" && test -z "$(find "$EVERMATTER_SECRET_TMPFS_DIR" -maxdepth 1 -name '*exomem*' -print -quit)"
unset SOPS_AGE_KEY_FILE EVERMATTER_SECRET_TMPFS_DIR
```

Record end time and only the content-free result. Destroy the environment.
