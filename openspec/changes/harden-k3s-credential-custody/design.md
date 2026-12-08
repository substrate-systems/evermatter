## Decisions

- K3s reads its server and agent join credentials through `token-file` and `agent-token-file`. The files are root-only `0600`; the rendered configuration names paths but carries no token values.
- The etcd snapshot keys leave `config.yaml` entirely. K3s reads them as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from a mandatory root-only systemd `EnvironmentFile`. A shell-run `k3s etcd-snapshot` sends its own S3 settings, so the installed helper loads that environment file before execing K3s.
- The server validates that the selected server token is the token K3s currently runs. There is no override: a proper rotation rotates the running token before convergence, and an old-snapshot restore first selects the snapshot's token version.
- Credential rotation is one operator-only script. It refuses a non-tmpfs work directory, a dirty tree outside its own outputs, a NotReady fleet and an unexpected Terraform replacement plan. It prints only counts, status codes and the Terraform plan summary, never subprocess output or secret material.
- Production Ansible runs as `exomem-admin` with become and is operator-only. Agent sessions hold only the routine reader.
- `etcd-s3-config-secret` is rejected: K3s ignores it when other S3 flags are set, it has no retention key and it cannot serve a cluster-reset restore.

## Rollout

The operator converges the server first so the token files and environment file exist. The next rotation then runs only through the script, which pauses for the selection pull request before touching the running token.
