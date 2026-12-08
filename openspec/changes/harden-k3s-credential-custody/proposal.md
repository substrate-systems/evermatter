## Why

`config.yaml` was already root `0600`, and K3s writes the full server token to `server/token` on every start. The etcd keys in the environment file are likewise root-readable, as is the K3s process environment. The new `0600` files therefore do not change who can read the tokens or keys; root can. What they remove is the leak when someone reads `config.yaml` for its other settings. A wrong token selection can still stop the server at its next start. The next credential rotation needs a guarded, operator-only procedure before those values change again.

The acceptance bar, that an agent with ordinary production access cannot read the K3s tokens or etcd snapshot keys, holds only once root SSH leaves agent enrolment and the SOPS age identity moves to operator-only custody. Another programme owns that work; this change does not deliver it.

## What Changes

- Render K3s token references as root-only token files instead of token values in `config.yaml`; carry the etcd snapshot keys only in a root-only systemd environment file.
- Add the server-side guard that refuses a selected server token other than the token the server runs.
- Add the operator-only rotation script that escrows new ciphertexts, rotates the upload key and server token in order, converges, re-saves bootstrap data, proves old-token refusal and checks the snapshot bucket.
- Restrict production Ansible and root host access to operator sessions in the access documentation and specification.
- Rehearse the token-file configuration and server-token rotation on the disposable K3s-link cluster.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cloud-operator-access`: agent sessions hold only the routine reader; root host access, the admin kubeconfig, production Ansible and credential rotation are operator operator-only access.
- `cloud-node-pool`: K3s credentials stay out of rendered configuration, and a server-token change outside a rotation is refused.

## Impact

- `infra/ansible/roles/k3s`: token files, environment file, snapshot helper and validation guard.
- `infra/scripts/rotate_k3s_credentials.py`: new operator-only rotation procedure.
- `docs/runbooks`: operator-access, secret-handoff, restore and snapshot instructions.
- `infra/cloud-rehearsal`: K3s-link rendering and rotation checks.
- No application API, tenant data contract or cell behaviour changes.

This static operator-only access is not time-bounded or audited by this change.
