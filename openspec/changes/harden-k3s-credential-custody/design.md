## Decisions

- `config.yaml` was already root `0600`, and K3s writes the full server token to `server/token` on every start. The etcd keys in the environment file are likewise root-readable, as is the K3s process environment. The new `0600` files do not change who can read the tokens or keys; root can. They remove the leak when someone reads `config.yaml` for its other settings. The acceptance bar, that an agent with ordinary production access cannot read the K3s tokens or etcd snapshot keys, holds only once root SSH leaves agent enrolment and the SOPS age identity moves to operator-only custody. Another programme owns that custody work; this change does not deliver it.
- K3s reads its server and agent join credentials through `token-file` and `agent-token-file`. The files are root-only `0600`; the rendered configuration names paths but carries no token values.
- The etcd snapshot keys leave `config.yaml` entirely. K3s reads them as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from a mandatory root-only systemd `EnvironmentFile`. A shell-run `k3s etcd-snapshot` sends its own S3 settings, so the installed helper loads that environment file before execing K3s.
- The server validates that the selected server token is the token K3s currently runs. A proper rotation rotates the running token before convergence. An old-snapshot restore uses the one-shot `k3s_etcd_restore` input, which accepts the snapshot token only while K3s's cluster-reset flag file exists between the reset and the server's first start.
- Credential rotation is one operator-only script. It refuses a non-tmpfs work directory, a dirty tree outside its own outputs, a NotReady fleet and an unexpected Terraform replacement plan. It prints only counts, status codes and the Terraform plan summary, never subprocess output or secret material.
- Production Ansible runs as `exomem-admin` with become and is operator-only. Agent sessions hold only the routine reader.
- `etcd-s3-config-secret` is rejected: K3s ignores it when other S3 flags are set, it has no retention key and it cannot serve a cluster-reset restore.

## Rollout

The operator converges the server first so the token files and environment file exist. The next rotation then runs only through the script, which pauses for the selection pull request before touching the running token.

The EnvironmentFile to `AWS_*` path is proven by source reading and the CI rehearsal only. No alert fires on snapshot age; that gap belongs to a later change and is not built here.
