<!-- authority:non-specification -->

# Evermatter Cloud platform deployment

This runbook converges the K3s fleet and upgrades the `exomem-platform` Helm
release: cellctl, the Cloud gateway and ingress, storage, the scheduler and its
observability. Cell images roll out through cellctl, not through this release.

## Setting names

The chart, cellctl and the cells take every Evermatter setting under the `EVERMATTER_` prefix.
A reader still accepts the earlier `EXOMEM_` prefix. The Cloud runbooks keep an `EXOMEM_` name
only where something other than your shell reads that name:

- The Substrate control plane's settings, such as `EXOMEM_ADMIN_TOKEN` and `EXOMEM_DEPLOY_TOKEN`,
  and the GitHub, Vercel and Bitwarden Secrets Manager names of their values, among them the
  `EXOMEM_SUBSTRATE_URL` variable of the `cloud-deploy` environment.
- The scheduler's secret `EXOMEM_HOSTED_SCHEDULER_SECRET`, whose name the control-plane contract file fixes.

Every shell variable that you export for a runbook command takes the `EVERMATTER_` prefix. The
operator tools (`platform_upgrade.py`, `cloud_deploy.py`, `ansible_with_sops.sh`) also still read
the earlier `EXOMEM_` name when the new one is unset. The shell variables are
`EVERMATTER_PLATFORM_VALUES`, `EVERMATTER_UPGRADE_DIR`, `EVERMATTER_KEY_RETENTION_VALUES`,
`EVERMATTER_REPOSITORY`, `EVERMATTER_CELLCTL_DSN`, `EVERMATTER_SUBSTRATE_URL`,
`EVERMATTER_ADMIN_TOKEN`, `EVERMATTER_SECRET_TMPFS_DIR`, `EVERMATTER_DEDICATED_HOSTS`,
`EVERMATTER_ADMIN_ADDRESSES`, `EVERMATTER_ACTIVE_SECRET_REGISTRY`,
`EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY`, `EVERMATTER_REPLACEMENT_PLAN` and
`EVERMATTER_FLEET_INVENTORY`. The `cloud-deploy` job sets `EVERMATTER_DEPLOY_TOKEN` and
`EVERMATTER_CLOUD_DEPLOY_ALERT_URL` for its script. When a tool finds both names of one input set
to different values, it stops and names both variables without their values. Unset one of them.
Each runbook section that needs `EVERMATTER_ADMIN_TOKEN` loads it for its steps only and ends with
`unset EVERMATTER_ADMIN_TOKEN`.

A shell from before the rename exports only the `EXOMEM_` names, and the runbook commands stop on an
empty `EVERMATTER_` name. In that shell, copy each earlier name to its new name once. The loop
unsets the earlier name when both then hold the same value, so a later export of one name cannot
conflict. The loop leaves out `EVERMATTER_ADMIN_TOKEN`, which stays in the shell for one section only. The
loop and the earlier names above go when task 5.1 of `rename-agent-surfaces-to-evermatter` removes the old names.

```bash
for name in PLATFORM_VALUES UPGRADE_DIR KEY_RETENTION_VALUES REPOSITORY CELLCTL_DSN SUBSTRATE_URL SECRET_TMPFS_DIR DEDICATED_HOSTS ADMIN_ADDRESSES ACTIVE_SECRET_REGISTRY ACTIVE_SECRET_REGISTRY_PUBLIC_KEY REPLACEMENT_PLAN FLEET_INVENTORY; do new="EVERMATTER_$name"; old="EXOMEM_$name"; [ -n "${!old:-}" ] || continue; export "$new=${!new:-${!old}}"; if [ "${!new}" = "${!old}" ]; then unset "$old"; fi; done
```

## Preconditions

Production mutation always uses a saved plan; a second plan is never computed
during apply.

Use `infra/scripts/plan.sh` for plan preparation. It deletes its temporary raw
JSON and emits a separate `<saved-plan>.review.json` containing resource addresses
and actions only. Review configuration in the owning IaC source; this summary
does not contain configuration values. Saved binary plans and raw `terraform
show -json` output can contain plaintext credentials despite Terraform's
`sensitive` display markers. Never print, search or pass them to an agent or
reviewer; only the value-free summary is review material.

Prepare one private values file for the release. It must set:

- `platformJobs.image` to the current Cloud cell image,
  `ghcr.io/substrate-systems/evermatter@sha256:<digest>` (`ghcr.io/artexis10/exomem@sha256:<digest>`
  for a release cut before the repository moved). The scheduler, its collector and
  alert evaluator run their mounted scripts on it.
- the reviewed Cloud values: `cellctl`, `cellData`, `cloudGateway`, `cloudIngress`,
  `artifactBroker`, `edge`, `capacity` and `cells`.
- `keyCustodian.image` to the release's key custodian image,
  `ghcr.io/substrate-systems/evermatter-key-custodian@sha256:<digest>`, when `keyCustodian.enabled` is `true`.
  "Choose the releases" in [Cloud key custody](cloud-key-custody.md#choose-the-releases) says where the digest comes from.
  The chart refuses to render the key custodian without it. A release without a key custodian image of its
  own refuses the value: remove it before you roll back to such a release.

- `protectedExecutor.image` to the release's protected executor image,
  `ghcr.io/substrate-systems/evermatter-protected-executor@sha256:<digest>`, when `protectedExecutor.enabled` is `true`.
  Take the digest from the protected executor attestation asset of the release that you choose. The chart refuses
  to render the executor without it.


Keep its mode `0600` outside the repository and set its path in
`EVERMATTER_PLATFORM_VALUES`.

## Administration access

Hosts have no public SSH. Operators and Ansible reach them over the company
NetBird with the existing key and host pin; the shared NetBird role admits
22/tcp on `wt0`. Keep a private JSON file outside the repository that maps each
inventory host name (`exomem-alpha`, `exomem-agent-<key>`) to its NetBird IP,
and pass it to the inventory generator with `--admin-addresses`. Hosts it omits
keep their public IPv4, which is closed. The shared control host is not in
this inventory; `substrate-systems/substrate-infra` administers it. The base
role refuses to run with no public SSH CIDR unless the host has `wt0` and UFW
admits 22/tcp on it.

Ansible uses plain OpenSSH, not `harness ssh`. Route only the NetBird
addresses through the workstation's NetBird SOCKS listener (the workstation
default is `127.0.0.1:21080`), with one `~/.ssh/config` block per host that also
reuses the existing host pin, as the managed desktop aliases do:

```
Host <NetBird IP>
  HostKeyAlias <public IPv4>
  ProxyCommand nc -X 5 -x 127.0.0.1:21080 %h %p
```

Do not set the proxy globally (`ANSIBLE_SSH_ARGS` or group-level
`ansible_ssh_common_args`): break-glass and new-agent runs connect to a public
IPv4, which the SOCKS listener cannot reach. `host_key_checking` stays on.

Break-glass is the Hetzner console or rescue system. A disposable host with
public inbound closed at both the Hetzner firewall and UFW returned over
NetBird after a soft reboot and a hard reset, and stayed publicly unreachable,
with console access confirmed (2026-10-05).

- A fresh host has UFW inactive, so a Terraform window is enough: set one CIDR
  in `admin_ssh_cidrs` and the same CIDR in `base_admin_ssh_cidrs`, so a base
  role run keeps admitting it once UFW is enabled.
- An existing host with NetBird down admits 22/tcp only on `wt0`, so neither
  Terraform nor Ansible can reach it. From the Hetzner console first run
  `ufw allow from <ip> to any port 22 proto tcp comment 'Evermatter administrator SSH'`,
  then open the same CIDR in Terraform. The managed comment lets the next
  Ansible run retire the rule.

Close the window once NetBird SSH works again: revert both lists to `[]`, apply
Terraform, and run the targeted Ansible command below. It deletes only rules
carrying the managed comment, never NetBird's or any other.

### Cutover to NetBird-only SSH

Confirm a fresh managed SSH connection over NetBird and console access for each
host first. Then, with `base_admin_ssh_cidrs: []` in the private group
variables, converge SSH access alone, one host at a time:

```bash
cd infra/ansible
ansible-playbook --inventory inventory.yml site.yml --tags admin_ssh --limit <host>
```

The tag runs fact gathering and the SSH access tasks only; no package upgrades
or K3s changes. Next, set `admin_ssh_cidrs = []`, review the saved foundation
plan (in-place rule removal on the alpha and agent firewalls only), and apply
it. `substrate-systems/substrate-infra` administers the shared control host.

Finally, run `sudo ufw status numbered` on every host and remove any public
22/tcp rule that remains with `sudo ufw delete <n>`, listing again after each
deletion. The role deliberately leaves uncommented and hand-written rules
alone, so these are the operator's to remove. Confirm port 22 is unreachable
from outside NetBird and a fresh managed connection still works.

## Converge the fleet

Run the gate only from current `main`. A checkout from before the flannel
backend and certificate cap guards carries no guard, and a run from it can
rewrite every node's firewall.

```bash
git fetch origin && test "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" && test -z "$(git status --porcelain)" && echo on-main
```

Expected result: `on-main`. If it prints nothing, stop, and update or replace
the checkout first. Git ignores the maintained group variables, so they do not
appear in the status.

```bash
infra/scripts/validate.sh
```

Generate non-sensitive inventory and run the governed two-pass convergence gate.
The gate converges the whole K3s fleet: the server, every Terraform agent and
every dedicated host. `site.yml` converges the inter-node firewall, the private
link and Tang to the inventory, so a run over part of the fleet would remove
the missing nodes' rules on every node it reaches. The shared control database
is not in this inventory; substrate-infra converges it.

The flannel MTU and the flannel backend each change through a reviewed
commit, merged and converged in an operator window
([Roll out the flannel MTU](cloud-dedicated-host.md#roll-out-the-flannel-mtu),
[Switch the flannel backend](cloud-dedicated-host.md#switch-the-flannel-backend)).
A gate run on a node that does not yet run at the committed value stops and
starts K3s there, before the window's own checks, and its output hides the
role's message. So from that merge until the window's last step, do not run
the gate. Once every node runs at the committed values, a gate run restarts
no K3s node for them. A gate run from a checkout at or after the commit
that added this paragraph stops before it changes anything in two cases: its
flannel backend differs from the one a node runs, or its certificate cap is
empty while the server runs one. An older checkout has no such guard. To fix
a stopped run, run the gate from current `main`, with the maintained group
variables copied in.

```bash
set -euo pipefail
umask 077
command -v jq >/dev/null
deploy_work_dir="$(mktemp -d)"
trap 'rm -rf -- "${deploy_work_dir}"' EXIT
terraform -chdir=infra/terraform/foundation output -json \
  | jq '{server_ipv4, private_node_ip, k3s_agent_nodes, vswitch} | with_entries(select(.value != null))' \
  > "${deploy_work_dir}/foundation-output.json"
infra/scripts/generate_ansible_inventory.py \
  "${deploy_work_dir}/foundation-output.json" "${deploy_work_dir}/inventory.json" \
  --admin-addresses "${EVERMATTER_ADMIN_ADDRESSES:?private NetBird address map required}" \
  --dedicated-hosts "${EVERMATTER_DEDICATED_HOSTS:?private dedicated host list required}"
# The version of each hosted-node Ansible variable that
# infra/contracts/active-ansible-selection-v1.json selects: server and agent
# tokens, etcd keys, Tang keys and passphrases.
fleet_vars_text="$(infra/scripts/active_ansible_vars.py hosted-node)"
mapfile -t fleet_vars <<< "${fleet_vars_text}"
infra/scripts/verify_ansible_convergence.py --inventory "${deploy_work_dir}/inventory.json" \
  "${fleet_vars[@]}"
```

The gate needs every inventoried K3s node reachable, and fails closed if one
is not. It removes nothing on the way: the firewall, WireGuard and Tang read
their peers from the inventory's groups, not from the hosts a run reaches.

- For a node that is down on purpose, append `-- --limit '!<node>'` to the
  gate. This passes only when the excluded node is the sole K3s agent and no
  WireGuard host is inventoried. The excluded node keeps its firewall rules,
  WireGuard peer and Tang access on every other node.
- Every agent's run reads the inter-node rules on every other K3s node ("Read
  every other K3s node's inter-node rules" in
  `infra/ansible/roles/k3s/tasks/agent.yml`). With a second agent, or with the
  server excluded, that read needs the excluded node, and the run stops with
  nothing removed.
- With any WireGuard host in the inventory, every node's private-link check
  needs each WireGuard host's public key. A run on that host reads it, or the
  host list records it as `wireguard_public_key`
  ([cloud-dedicated-host.md](cloud-dedicated-host.md#add-the-host)). A key that
  is neither stops the run in the same way.
- A gate run with `--limit` set to the server needs no agent to be reachable,
  once every WireGuard host's key is recorded. It is unproven until OpenSpec
  `move-cloud-cells-to-local-storage` task 6.6 runs it.
- A node that stays down for longer leaves the inventory through
  [cloud-node-pool.md](cloud-node-pool.md#remove-a-node) or
  [cloud-dedicated-host.md](cloud-dedicated-host.md#remove-the-host) before
  the next gate.

## Apply the active secrets

The registry must be re-signed against the kept matrix and active selection before
the next deployment. Removing a destination does not revoke its provider key or
delete its Kubernetes Secret. Complete the pending
[retirement disposal](cloud-hosted-retirement.md) separately.

Apply every declared active K3s ciphertext before installing the immutable
platform release. The registry is an Ed25519-signed, matrix-bound artifact from
the secret-release custodian and names one explicit version and ciphertext
digest for every active K3s destination. The deployment operator holds only the
registry public key. Missing, extra, stale, changed, or unsigned entries stop
deployment before Helm runs.

```bash
: "${EVERMATTER_ACTIVE_SECRET_REGISTRY:?set the signed active-secret registry path}"
: "${EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY:?set its trusted Ed25519 public-key path}"
infra/scripts/apply_active_sops_secrets.py \
  --matrix infra/contracts/secret-destinations-v1.json \
  --registry "${EVERMATTER_ACTIVE_SECRET_REGISTRY:?set EVERMATTER_ACTIVE_SECRET_REGISTRY}" \
  --registry-public-key "${EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY:?set EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY}" \
  --trust-contract infra/contracts/active-secret-registry-v1.json \
  --verify-only

infra/scripts/apply_active_sops_secrets.py \
  --matrix infra/contracts/secret-destinations-v1.json \
  --registry "${EVERMATTER_ACTIVE_SECRET_REGISTRY:?set EVERMATTER_ACTIVE_SECRET_REGISTRY}" \
  --registry-public-key "${EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY:?set EVERMATTER_ACTIVE_SECRET_REGISTRY_PUBLIC_KEY}" \
  --trust-contract infra/contracts/active-secret-registry-v1.json
```

## Run cellctl under its seccomp profile

By default cellctl's Pod runs under containerd's `RuntimeDefault` profile. The setting
`cellctl.seccompProfile: Localhost` runs it under the static profile in
`infra/helm/platform/files/seccomp/cellctl.json` instead. The profile is that default without pipe
splicing, System V message queues, extended attribute writes, fileless execution, `ptrace`,
`process_vm_*` and `modify_ldt`. It allows only the unix, inet and inet6 socket families and netlink route
sockets, and socket pairs only for unix. It covers amd64 nodes only.

The profile is static. A syscall that a later containerd adds to its default stays closed here. To change
the profile, edit `infra/seccomp/cellctl/main.go`, run `GOARCH=amd64 go run .` in that directory and
commit the new file. The Pod then needs the new file on its node first, as below.

The deploy identity changes container images only, so the switch is an operator Helm upgrade. A node that
joins later gets the file from the full `k3s` role run.

1. Run the role's `cellctl_seccomp` tag over every node, with the inventory from "Converge the fleet". Do not pass `--limit`.

   ```bash
   (cd infra/ansible && ansible-playbook --inventory inventory.yml site.yml --tags cellctl_seccomp)
   ```

2. Print the profile's digest, then list the nodes that carry its label.

   ```bash
   digest=$(sha256sum infra/helm/platform/files/seccomp/cellctl.json | cut -c1-12)
   echo "$digest"
   kubectl get nodes -l "node-restriction.kubernetes.io/exomem-seccomp-cellctl-${digest}=installed"
   ```

3. Check that the node that `cellctl.nodeSelector` selects is in the list. Stop here if it is not.
4. On each listed node, confirm that the profile file is still there. Run this command on the node.

   ```bash
   ls /var/lib/kubelet/seccomp/exomem/
   ```

   The output must name `cellctl-<digest>.json` with the digest from step 2. If it does not, run step 1 again.
5. Set `cellctl.seccompProfile: Localhost` in the private platform values.
6. Upgrade the release as in "Upgrade the release", then wait for cellctl.

   ```bash
   kubectl -n exomem-cloud rollout status deployment/cellctl --timeout=180s
   kubectl -n exomem-cloud get deployment cellctl -o jsonpath='{.spec.template.spec.securityContext.seccompProfile}'
   ```

Expected result: the second command prints `"type":"Localhost"` and `exomem/cellctl-<digest>.json`, and the
rollout completes. The `Recreate` strategy stops the old Pod first.

The upgrade command refuses a `Localhost` deploy, before it changes anything, when no Ready, schedulable node
matches cellctl's node selector, which includes amd64 and the label. If it does, run step 1 and start the upgrade again. The command does not read the file on the node.
A labelled node whose file is gone makes cellctl fail with `CreateContainerError`. Running cells keep serving,
but a cell that cellctl had stopped stays stopped until the file is back. Step 4 catches that case before the upgrade.

To revert, set `cellctl.seccompProfile: RuntimeDefault` and upgrade the release. Files and labels of an
older digest stay on the nodes and do no harm.

## Render and upgrade the release

### Prepare the cell image floor

Keep the image qualification record and admission bindings outside the Helm release. A Helm rollback must preserve the active floor.

1. Install the qualification record schema and publisher policy from `infra/image-admission`.
2. Verify each supported serving, stopped, rollback and scratch restore image against its signed Cloud release evidence. Run the release verifier in seed mode for each release. It checks the release's signed proof, prints the record entry and writes nothing.

   ```bash
   docker run --rm "$VERIFIER_IMAGE" --repository=ghcr.io/substrate-systems/evermatter=substrate-systems/evermatter --repository=ghcr.io/artexis10/exomem=Artexis10/exomem --workflow=.github/workflows/release-please.yml --family=cloud --predicate-type=https://exomem.dev/attestations/image-family/v1 --predicate-type=https://evermatter.ai/attestations/image-family/v1 --release v0.228.0 --print
   ```

   Set `VERIFIER_IMAGE` to the digest-pinned verifier image of the release that you run, from its verifier attestation asset (step 2 of [Start the release verifier](#start-the-release-verifier)). Pass the same `--repository` pairs that `cellctl.cellImageRepositories` holds. Pass `--predicate-type` once for each type in `acceptedFamilyPredicateTypes` of `infra/helm/platform/files/image-admission-v1.json`; an image verifies when one type does. Expected result: a JSON object that maps each `repository@digest` to its version. A pair with no image for that release stays out of the object, and the command exits non-zero when no pair verified.
3. Populate the current qualification record with the floor and the entries that step 2 printed. The verifier cannot create the record.
4. Install the workload qualification policy and bindings. Prove an unqualified image is refused in managed and scratch namespaces.
5. Account for live Pods, older revisions and pending Jobs. Drain any unqualified workload before enabling closed workload enforcement.
6. Set `operatorDeploy.minimumRelease` to the verified floor and use the platform upgrade command. It checks the independent admission resources. It also waits until no Kyverno webhook rule can stop a cell Pod, StatefulSet or Job while Kyverno is down: a rule counts only when it fails closed and its selectors match the labels the cell objects and namespaces render with. If such a rule stays, the command stops: wait until `deployment/kyverno-admission-controller` is Ready, then rerun it. Start no cell create or upgrade while a rule stays on a Ready Kyverno.

The platform upgrade command omits `--atomic` when the independent floor is selected. If an upgrade fails, correct the cause and rerun it. Use a manual platform rollback only with a revision that preserves the independent admission mode and the controller's qualification check. While the backup retention floor is set, the upgrade command also refuses any render that lacks `CELLCTL_ENFORCE_POD_TEMPLATES=true`, because the floor alone does not close the Pod template, and the chart's closed templates (`cellOperations.enforcePodTemplates`, off by default) keep injected code out of the containers that hold a repository credential. A manual `helm rollback` skips that check, so roll back by hand only to a revision with `cellOperations.enforcePodTemplates` on. The CI job "Scoped image admission runtime" checks that cell creation, Pod replacement, an upgrade, a cell rollback, a backup and a scratch restore are admitted while Kyverno is down. It does not check image pulls, serving, a platform rollback or a failed platform upgrade with Kyverno down. Before activation, rehearse a failed upgrade and a supported rollback with the registry unavailable.

The release verifier adds an image only after its published proof qualifies. The signed family proof must name the release tag, the tag's commit, the release workflow and the builder of the configured repository pair. A desired image awaiting qualification leaves the current cell serving.

### Start the release verifier

The release verifier is a CronJob in `exomem-release-policy` that runs every five minutes, under the `release-verifier` account of `infra/image-admission`. It is off until you turn it on. It is a root of trust for which images run in a cell that holds the backup credential, so the admission policy below limits it to the repositories that you list.

1. Apply the list of repositories, then the policy, then the binding, in this order. A binding without its list refuses every append by the verifier.

   ```bash
   kubectl apply -f infra/image-admission/release-verifier-repositories.yaml
   ```

   ```bash
   kubectl wait --for=condition=Established crd/cellimagerepositorysets.release.exomem.io --timeout=60s
   ```

   ```bash
   echo '{"apiVersion":"release.exomem.io/v1alpha1","kind":"CellImageRepositorySet","metadata":{"name":"current","namespace":"exomem-release-policy"},"spec":{"repositories":["ghcr.io/substrate-systems/evermatter","ghcr.io/artexis10/exomem"]}}' | kubectl apply -f -
   ```

   ```bash
   kubectl apply -f infra/image-admission/release-verifier-policy.yaml
   ```

   ```bash
   kubectl apply -f infra/image-admission/release-verifier-policy-binding.yaml
   ```

   ```bash
   kubectl get validatingadmissionpolicy exomem-release-verifier-repositories -o jsonpath='{.status.typeChecking.expressionWarnings}'
   ```

   Expected result: the last command prints nothing. List here the same `ghcr.io` repositories as `cellctl.cellImageRepositories`. A repository in only one of the two lists is refused or never checked, and neither case widens the verifier's rights.
2. Set `releaseVerifier.image` to the digest in the release's verifier attestation asset. The asset is named `evermatter-image-release-verifier-<commit>-<digest>-<run>-<attempt>.sigstore.json`; a release cut before the name switch names it `exomem-image-release-verifier-...`. Check the digest with `gh attestation verify oci://ghcr.io/substrate-systems/evermatter-release-verifier@sha256:<digest> --repo substrate-systems/evermatter --signer-workflow substrate-systems/evermatter/.github/workflows/release-please.yml --source-ref refs/tags/v<version>`.
3. The first release that publishes the verifier image creates a new `evermatter-release-verifier` package. The verifier CronJob has no image pull secret, so set the package's visibility to public in the organisation's GitHub package settings before the first Job runs.
4. Set `releaseVerifier.enabled` to `true` and upgrade the release.
5. After five minutes, list the verifier's Jobs.

   ```bash
   kubectl -n exomem-release-policy get jobs -l app.kubernetes.io/name=release-verifier
   ```

   Expected result: the newest Job shows `Complete`, and `kubectl -n exomem-release-policy get cellimagequalification/current -o jsonpath='{.spec.images}'` lists each release at or above the floor.

A failed Job alerts nobody. The one alert is the cloud-deploy canary: a release whose image the verifier never records fails the canary when `CLOUD_DEPLOY_POLL_TIMEOUT_SECONDS` ends (3600 seconds by default). When that happens, read the newest failed Job's log.

- A line that starts `refused` names an image and the reason that its check failed. Any `gh` failure counts as a refusal, including a failed read of Sigstore's trusted root or log, so the cause can be an outage and not a forged proof. Check the Sigstore status, then run the check again: delete the last retry Job, if one exists, and create a new one. A refusal that repeats with the same reason on a healthy Sigstore is a proof that does not hold: do not add that image to the record by hand until you know the cause.

  ```bash
  kubectl -n exomem-release-policy delete job release-verifier-retry --ignore-not-found
  ```

  ```bash
  kubectl -n exomem-release-policy create job --from=cronjob/release-verifier release-verifier-retry
  ```
- A line that starts `failed` names a lasting failure, and the Job exits non-zero. `the record exomem-release-policy/current could not be read` and `the in-cluster Kubernetes configuration could not be loaded` name what to check; `tags of <repository> could not be read` means the tag read failed. `the API server refused the entry` names the remedy: when the line names the policy `exomem-release-verifier-repositories`, list the repository in CellImageRepositorySet `current` as step 1 does; otherwise a full record (1024 entries) refuses every entry, and you raise the floor as the next section says.
- A line that starts `pending` is normal. A release's tag exists before its image and proof, and the next run tries again. A run that reaches its deadline also leaves the unchecked releases `pending`, and the next run continues with them.

### Raise the cell image floor

A raise narrows the images that a compromised `cellctl` can choose. It deletes every recorded image below the new
floor, so no cell can start, restore or roll back onto one. The command refuses the raise while a workload or
recovery in an admitted namespace still needs a removed image, and it names each one. Run it from a checkout of the
release that the platform runs, in an admin session.

Treat a raise as irreversible. Only a cluster-admin can undo it, by deleting the record and creating it again with a
lower floor. While the record is missing, admission refuses every cell start. Never delete the record for another reason.

An etcd snapshot restore from before a raise also brings back the old floor and the removed images. After such a
restore, run the raise again, as step 6 of
[After restoring etcd from an older snapshot](cloud-node-loss.md#after-restoring-etcd-from-an-older-snapshot) says.

1. Move the fleet `cell_image` and every cell's desired image to an image at or above the new floor.
2. Wait until the release verifier has recorded an image at or above the new floor.
3. Run `uv run --frozen python infra/scripts/raise_cell_image_floor.py X.Y.Z`, with the floor written without a `v`.
4. Read the first output line.

Expected result: the first line reads `Raised the cell image floor from A to X.Y.Z`, followed by `Admission refuses the
removed images and admits the kept ones`. A `warning:` line names an image below the new floor that the control
database can start a cell on: the fleet `cell_image`, a desired image, the rollout's last good image, or the last
image of a cell that has no StatefulSet. Repeat step 1 for it. A `warning:` line that says the targets are unknown
means the read failed, so none of those images was checked. Check them by hand with the steps below. A `warning:` line that says the floor stays below the configured minimum means the next platform upgrade stops until you raise the floor again. A `note:` line names an image that the record
never held, which admission already refuses.

The command reads the database through a one-off Pod that copies the live `cellctl` Deployment's pod template, so the
read works while `cellctl` is scaled to 0. It reads before the patch and again for the report, and it deletes the Pod each
time. To check the four images by hand, when the targets are unknown:

1. Run the query that lists every image that can start a cell, with its release from the image history.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "WITH images AS (SELECT 'fleet cell_image' AS source, value #>> '{}' AS image FROM exomem_cloud_settings WHERE key = 'cell_image' UNION SELECT 'last_good_image', last_good_image FROM exomem_cloud_rollout WHERE id = 1 UNION SELECT 'desired_image', desired_image FROM exomem_cloud_cells WHERE desired_state <> 'deleted' UNION SELECT 'observed_image', observed_image FROM exomem_cloud_cells WHERE desired_state <> 'deleted') SELECT images.source, images.image, history.release_tag FROM images LEFT JOIN exomem_cloud_image_history history ON regexp_replace(history.image, '^.*@', '') = regexp_replace(images.image, '^.*@', '') ORDER BY 1, 2"
   ```

2. List the images that the record keeps.

   ```bash
   kubectl -n exomem-release-policy get cellimagequalification/current -o jsonpath='{.spec.images}'
   ```

3. Move each image of step 1 that step 2 does not list onto a kept image, as step 1 of the raise says, when its
   `release_tag` is empty or below the floor. Before you change a StatefulSet's image by hand, confirm a current backup of
   that cell: a change by hand gets no pre-upgrade backup or barrier check. Leave an image at or above the floor that
   step 2 does not list. It waits for the release verifier to record it.

Expected result: every image of step 1 appears in the record, has a `release_tag` at or above the floor, or sits in an
empty row.

When the first line starts with `Refused`, the command changed nothing in this run. Each listed item names its next action.

1. Clear each listed item, or wait for it to finish.
2. Run the command again.
3. If the list keeps changing or an item has no explanation, note the replica count of `cellctl`.
4. Run `kubectl -n exomem-cloud scale deployment/cellctl --replicas=0`. Cells keep serving, but no backup, upgrade or relocation starts.
5. Clear or wait out each listed item, then run the command again.
6. When the command raises the floor, scale `cellctl` back to the noted replica count.

Expected result: the command raises the floor, and `cellctl` runs at its noted replica count.

When the first line starts with `The patch call failed`, the command could not read the record afterwards, so it does
not know whether the floor was raised. A line that says the record still holds the old floor means it was not raised.
The output also names one image that the raise removes.

1. Run the command again with the same floor. It reads the record first.
2. Read the first line. `The floor is already X.Y.Z` means the earlier patch took effect.
3. If the first line starts with `Record raised, enforcement of the removed set unconfirmed`, nothing names a removed image of known release, so nothing was probed. An image of unknown release is never a probe, because every record refuses it. Run the command again with `--probe IMAGE`, using the image that the first run named.
4. If no earlier output names one, list the image history and pick an image whose release is below the floor and that `kubectl -n exomem-release-policy get cellimagequalification/current -o jsonpath='{.spec.images}'` no longer lists.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT image, release_tag FROM exomem_cloud_image_history WHERE release_tag IS NOT NULL ORDER BY release_tag"
   ```

Expected result: the run probes admission with a removed image, then prints
`The floor is already X.Y.Z. Admission refuses the removed images and admits the kept ones.`, or `The floor is X.Y.Z.` after a
`--probe`. At the held floor, an image that the record does not hold counts as removed when its release in the image
history is below the floor or unknown. A workload that names one makes the command exit 2 with its next action.
An image at or above the floor that the verifier has not recorded yet only appears as a `note:` line.

When the first line starts with `Record raised, but workloads or recoveries still name a removed image`, the floor is
raised and admission refuses each listed item. A compromised `cellctl` that moved a cell onto a removed image during
the raise leaves that cell stuck here, even after `cellctl` is honest again.

1. Read each listed item. Each names its next action.
2. If an item has no explanation, run `kubectl -n exomem-cloud scale deployment/cellctl --replicas=0` and keep it there.
3. Clear each item, or wait for it to finish.
4. For each removed image that a listed item names, run the command with `X.Y.Z --probe IMAGE`.

Expected result: each probe prints `The floor is X.Y.Z. Admission refuses the removed images and admits the kept ones.`

When the first line starts with `Record raised, enforcement unconfirmed`, no probe has shown that admission refuses a
removed image. Treat the removed images as still admitted, and keep `cellctl` at 0 if you paused it.

1. Read the lines under the first line. Each names a namespace and what its probe saw.
2. Run the command on the `Probe again with:` line.
3. If it still fails after five minutes, run `kubectl get validatingadmissionpolicy exomem-qualified-cell-image -o jsonpath='{.status.typeChecking}'`.
4. Fix the cause that the probe lines or the type-checking output name, then run step 2 again.

Expected result: the probe command prints `The floor is X.Y.Z. Admission refuses the removed images and admits the kept ones.`

### Turn on the hourly retention floor

The floor makes admission refuse every `daily` backup in a cell namespace, and every other command that holds a
backup repository's credential, except the fixed `cell-backup` (hourly, none or restore-point), `cell-restore`, `cell-original-offer`
and restic verification commands. It also refuses a shared process namespace in a pod that holds the credential, an
ephemeral container that targets a container that holds it, and an exec lifecycle hook or exec probe on such a container. Cells keep their daily and weekly restore points. The step
cannot be undone: the record policy refuses a change that removes the field. The operator restore tools must come from a release that
includes this fix: an older tool renders a restore Job with a shell fallback, and the floor refuses that Job.

1. Confirm that you measured the fleet cost of hourly retention and accepted it.
2. Confirm that `operatorDeploy.enabled` is `true`, `operatorDeploy.minimumRelease` is set and `cellOperations.enforcePodTemplates` is `true`. cellctl reads the floor only when the first two are set.
3. Confirm that every pruning Pod runs with the source and writer fence that the `contain-cloud-controller-compromise` design requires.
4. Apply the record schema and its policy first, from the repository root.

   ```bash
   kubectl apply -f infra/image-admission/qualification-record.yaml
   kubectl wait --for=condition=Established crd/cellimagequalifications.release.exomem.io --timeout=60s
   ```

5. After the schema is established, apply the workload policy and its bindings.

   ```bash
   kubectl apply -f infra/image-admission/workload-qualification.yaml -f infra/image-admission/workload-qualification-bindings.yaml
   kubectl get validatingadmissionpolicy exomem-qualified-cell-image -o jsonpath='{.status.typeChecking.expressionWarnings}'
   ```

6. Set the floor.

   ```bash
   kubectl -n exomem-release-policy patch cellimagequalification/current --type=merge -p '{"spec":{"backupRetentionFloor":"hourly"}}'
   kubectl -n exomem-release-policy get cellimagequalification/current -o jsonpath='{.spec.backupRetentionFloor}'
   ```

7. Wait 16 minutes. A backup Job that began before step 6 ends within its 900 s deadline.
8. Read the cellctl log for a failed read of the floor.

   ```bash
   kubectl -n exomem-cloud logs deployment/cellctl --since=30m | grep 'backup retention floor' || echo 'no floor read error'
   ```

Expected result: the second command of step 5 prints nothing, the second command of step 6 prints `hourly`, and step 8 prints
`no floor read error`. Count the floor in force only after step 7. From then on cellctl renders `hourly` backups and admission refuses `daily`.

Steps 4 and 5 apply on their own whenever a release changes `infra/image-admission`. Run them before the next platform upgrade: the
upgrade command compares the live policies with this checkout and stops when they differ. They change no decision while the record has no floor.

Never delete or recreate the record. A new record has no floor, and a deleted record denies every cell start until you restore it.
The floor binds every Job and Pod that holds a cell's repository credential, stored-key cells included. It cannot stop cellctl:
cellctl holds a stored-key cell's backup password and key, so it can prune that cell's repository without a Job. Until
D5 and D9 of the design move stored-key cells onto the custodian's keys, only Object Lock limits cellctl there.

The floor alone fixes the retention token and the command. It does not pin environment names or mounts, so
containment of injected code under the floor relies on the chart's closed templates (`cellOperations.enforcePodTemplates`,
step 2). While the record holds the floor, the upgrade command refuses a render with that setting off. Step 2 and a
manual `helm rollback` are not checked: confirm the setting yourself, and roll back by hand only to a revision with it on.

### Enable the protected executor

`protectedExecutor.enabled` is `false` by default and a release changes nothing until you set it. When it is
`true`, the chart renders the executor in its own namespace (`protectedExecutor.namespace`). It needs
`cert-manager.enabled`, which issues the executor's serving certificate. The executor reads each restore worker's
Pod, claim, volume and LogicalVolume from the Kubernetes API with get-only access.

1. Create the control database role `exomem_executor` where you create `exomem_cellctl`.
2. Create the Secret `protectedExecutor.databaseDsnSecretName` in the executor namespace, with the role's DSN under the key `protectedExecutor.databaseDsnSecretKey`.
3. Generate the shared HMAC secret: 32 or more printable ASCII characters, no whitespace.
4. Create the Secret `protectedExecutor.restoreSecretName` in the executor namespace with that secret, and give Substrate the same value.
5. Set `protectedExecutor.substrateOrigin` to Substrate's https origin. If Substrate answers on a private address, set `protectedExecutor.substrateEgressCidrs` to it.
6. Set `protectedExecutor.metricsScrapeNamespace` to the namespace of your metrics scraper, or leave it empty to admit none.
7. When `cellOperations.allowProtectedExports` is `true`, also create the Secret `protectedExecutor.stagingSecretName`
   in the executor namespace, with the `executor_staging` key's fields `keyId` and `applicationKey`. The Pod mounts it
   only with the switch on. If the Secret is missing, the executor still serves restore and registration while every
   export step answers `EXPORT_EXECUTOR_STAGING_UNAVAILABLE`; create the Secret and roll the executor again. If object
   storage answers on a private address, set `protectedExecutor.stagingEgressCidrs` to one `/32` entry for that host,
   never to a network range.
8. Render and apply the release. The executor becomes Ready.

A faulty kubelet or storage driver that mounts another volume than the Pod's claim names is outside this design.

### Render the key retention sources

Do this before every platform upgrade. The sources tell `cellctl` when the platform copies of a deleted cell's
keys expire, as [Cloud cell deletion](cloud-cell-deletion.md#when-the-platform-copies-of-a-deleted-cells-keys-expire) says.
An upgrade does not wait on the render. The chart's default is an empty list, so a cell deleted before the next
upgrade with the render gets no key-expiry date. Without `EVERMATTER_KEY_RETENTION_VALUES`, the upgrade command prints one warning line that says so.
The render reads each backup bucket's lifecycle rules and lock back from the provider, so a source cannot be older
than the bucket's real rules. It refuses a source that it cannot prove, and writes no file then.

1. Write the three Terraform output files into the private upgrade directory. The control-durability root lives in the infrastructure
   repository. The files hold the roots' sensitive outputs, so keep them there and delete them in step 4.

   ```bash
   : "${EVERMATTER_UPGRADE_DIR:?set a private upgrade directory outside the repository}"
   umask 077
   terraform -chdir=infra/terraform/durability output -json > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/durability.json"
   terraform -chdir=infra/terraform/cell-data output -json > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/cell-data.json"
   terraform -chdir=<infrastructure repository>/infra/terraform/control-durability output -json > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/control-durability.json"
   ```

2. Set the six environment variables of the list-only keys, from the private store where you keep them. Never write a key on a command line.
   `B2_WATCHER_FOUNDER_KEY_ID` and `B2_WATCHER_FOUNDER_KEY` read the durability root's bucket.
   `B2_WATCHER_CELL_DATA_KEY_ID` and `B2_WATCHER_CELL_DATA_KEY` read the cell-data root's bucket and its lock.
   `B2_WATCHER_CONTROL_DB_KEY_ID` and `B2_WATCHER_CONTROL_DB_KEY` read the control-database backup bucket.
   They are the key watcher's keys, so the key watcher's environment names them too.
3. Run the render. It prints one line for each source that it refuses, with a reason token and no bucket, key or account.

   ```bash
   uv run --frozen python infra/scripts/render_key_retention_sources.py --durability "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/durability.json" --cell-data "${EVERMATTER_UPGRADE_DIR}/cell-data.json" --control-durability "${EVERMATTER_UPGRADE_DIR}/control-durability.json" --output "${EVERMATTER_UPGRADE_DIR}/key-retention-sources.json"
   ```

   Expect `wrote 3 key retention sources`. Each token says what to fix:
   `CREDENTIAL_MISSING` is a key that step 2 left unset; `READBACK_FAILED` is a key that the provider refused;
   `BUCKET_NOT_FOUND` is a bucket that the account does not list;
   `RULE_SHAPE`, `LOCK_UNREADABLE` and `RULES_UNREADABLE` are a bucket whose rules or lock the render cannot read as a window;
   `READBACK_DIFFERS_FROM_APPLIED` is a bucket whose rules differ from the days that the control-durability output states, so apply its Terraform first;
   `UNFINISHED_UPLOADS_UNBOUNDED` is a bucket rule that does not cancel unfinished uploads, so apply its root's Terraform first
   and update that bucket's `lifecycleRules` in the key watcher's pinned set in the same step;
   `OUTPUT_MISSING` is an output file that lacks a value. Do not edit the file by hand.
4. Delete the three Terraform output files. Set the path of the render in `EVERMATTER_KEY_RETENTION_VALUES`.

   ```bash
   rm "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/durability.json" "${EVERMATTER_UPGRADE_DIR}/cell-data.json" "${EVERMATTER_UPGRADE_DIR}/control-durability.json"
   export EVERMATTER_KEY_RETENTION_VALUES="${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/key-retention-sources.json"
   ```

Pass the render after the private values file, so it replaces the empty list. Helm merges later files over earlier ones.
The upgrade command and the manual fallback both pass it when `EVERMATTER_KEY_RETENTION_VALUES` is set, and go ahead without it otherwise. A planned retention change
updates the Terraform and the key watcher's pinned set together, which raises no drift alert, so render again and upgrade then.
`cellctl.keyRetentionMaxAge` (30 days by default) sets how old a source may be at a cell's last live key. Keep it longer than the usual time between platform upgrades.

Expected result: the file holds only `cellctl.keyRetentionSources`, each entry with an `observed_at` from the render.
After the upgrade, `kubectl -n exomem-cloud get deployment cellctl -o jsonpath='{.spec.template.spec.containers[0].env}'` lists `CELLCTL_KEY_RETENTION_SOURCES` with three entries.

### Upgrade with the command

`infra/scripts/platform_upgrade.py` runs the review, the upgrade, the verify, the platform
Deployment record and the `cloud-deploy` dispatch (automate-cloud-releases D7). It runs in steps,
so that one person approves one release once:

- `card <tag>` prints what the approval covers and reads no cluster;
- `plan <tag>` runs the whole review and changes nothing;
- `apply <plan.json>` upgrades from that plan;
- `run <tag>` does the plan, the apply and the wait for the canary in one attended command. It never undoes.

No command undoes an upgrade: "Undo an upgrade" is a manual procedure.

Each step runs in an admin session with the operator's presence, except `card`.
`platform_upgrade.py <tag>` still runs the review and the upgrade in one process, with no plan file and no scope.
It prints that it does so; use `run`, or `plan` and `apply`.
Each review step stops the command before anything changes. `EVERMATTER_UPGRADE_DIR` is a private
directory outside the repository; the command keeps the tag's checkout, the render, the dry
run and the plan there. A render holds the private values, so keep it out of tickets and chat.
Helm and kubectl must reach the cluster API from the machine that runs the command.
Install the Conftest version in `infra/tool-versions.env` on that machine.
The command checks the rendered CSI workloads with the release's policy before it changes the cluster.
It waits for the CSI node DaemonSet to roll out before it records success.

With `EVERMATTER_CELLCTL_DSN` set, the command runs the tag's schema check locally against that DSN.
Without it, the command streams the tag's cellctl package, and the key custodian package that it imports, into the running cellctl pod's writable `/tmp`.
It runs `/opt/cellctl/bin/python -m cellctl.schema_check --dsn-env CELLCTL_DATABASE_DSN` with `PYTHONPATH` pointing to the temporary copy, then removes it.
A failed check stops at `schema-check` before the upgrade changes anything. This path needs a running cellctl pod.
The command's review line says which path ran. In the pod, the tag's code runs on the live image's libraries.
An import error there means the tag needs a library that the running image lacks.
In that case, run the check from a one-off pod on the tag's cellctl image, with the cellctl DSN Secret.
Give that pod what lets the cellctl pod reach the control database:

- the label `app.kubernetes.io/name: cellctl`. Namespace `exomem-cloud` denies egress by default, and the
  `cellctl` NetworkPolicy opens port 5432 only for that label, and only to `cellctl.databaseEgressCidrs`;
- the same `nodeSelector` as the cellctl Deployment (`cellctl.nodeSelector`, a control-plane node in production);
- the DSN from key `dsn` of Secret `exomem-cellctl-database-dsn` (`cellctl.databaseDsnSecretName`), in `CELLCTL_DATABASE_DSN`.

Namespace `exomem-cloud` enforces the Pod Security `restricted` profile, so the pod also needs
`runAsNonRoot`, the `RuntimeDefault` seccomp profile, `allowPrivilegeEscalation: false` and all
capabilities dropped. A plain `kubectl run` is refused, and the refusal names the missing fields.

#### Approve one release

One approval covers one release. Its scope is `platform-upgrade <tag>`, with no plan: the plan does not exist yet
when the person approves, and the plan's own cluster reads need the scope. The plan still binds what the apply
changes, because the apply stops at the first difference from it.

1. Print the card. It reads git and GitHub only, so it needs no approval.

   ```bash
   uv run --frozen python infra/scripts/platform_upgrade.py card "$TAG"
   ```

   Expect the tag, the scope, the live tag as the newest successful platform Deployment records it (not read from
   the cluster), the changed files under `infra/helm/platform` by area, the image pins in the chart's values that
   differ, the platform barriers to cross, and one line on the undo: supported, not supported or unchecked. The private
   values may pin more images than the card shows. The card holds no undo steps: `plan` prints them. The card says when
   the undo is not supported: when a one-way barrier is open, or when the private values select the
   cell image floor. Set `EVERMATTER_PLATFORM_VALUES` for the card to read the floor from your private values file. It
   reads that file on your machine and prints nothing from it. Without the file, the card says the undo is unchecked,
   and `plan` then judges it from the rendered release.
   When the newest record already names the tag, the card says that the platform already runs it, and that an approval of
   `platform-upgrade <tag>` covers a rerun of `run <tag>`, which applies the same release again, or the manual undo in
   "Undo an upgrade". It prints no upgrade card.
2. Ask for the approval of `platform-upgrade <tag>`, and show the card.
3. Set `EVERMATTER_UPGRADE_END_COMMAND` to the command that ends the approval. `plan`, `apply` and `run` refuse to start
   without it, before any read, and also when the value has unbalanced quotes or its first word is not an installed program.
   They print the `approval:` line that the next section describes.

`plan`, `apply` and `run` set the scope in the environment of every child process, from the first child process on,
because Helm keeps its release records in Secrets. A harness that grants production access reads it there.
The scope grants the write verbs, so `plan` runs under the same scope as `apply`.

Every exit of the three commands does one of two things. After the scope is set, the command runs the end command: after
a success, a failure, a stop in the settings, and a SIGTERM or SIGHUP. It prints `the approval is ended` only after the
end command returned 0. When the end command fails, it prints `the approval may still be open` with the command's error.
Before the scope is set, the command runs no end command and prints one `approval:` line instead. That line says that the
approval is not ended, and gives the end command to run by hand, with the scope words. The exits before the scope is set
are:

- an error in the arguments, and `-h`;
- an end command that is unset, has unbalanced quotes, or names a program that is not installed;
- a tag that is no release tag, such as `latest`;
- for `apply`, a plan file that cannot be read or is not the one `plan` wrote;
- a SIGTERM or SIGHUP that arrives before the scope is set.

The line names the tag only when the command knew a release tag. Otherwise it reads `platform-upgrade <tag>`: put the
tag that you approved there. When `EVERMATTER_UPGRADE_END_COMMAND` is unset, it reads `<your end command>`.

A shell line outside the command can stop before the command starts, such as a `:?` guard. It prints no `approval:`
line. After any such stop, end the approval by hand if you approved: run `$EVERMATTER_UPGRADE_END_COMMAND
platform-upgrade <tag>`.

The end command must return within 4 seconds: after the step, and on a SIGTERM or SIGHUP, the command waits that long for it,
then goes on without it. A SIGTERM or SIGHUP that arrives while the end command runs after the step stops the process at
once, with the signal's status, and says that the approval may still be open.
No command leaves a write grant open, so a rerun after a
stop needs a new approval, and an `apply` after a `plan` does too. `run` is the command that keeps one approval from
its plan to the end of its apply. If a command is killed before it can end the approval, or says that the approval may
still be open, end the approval by hand: run the end command with the two scope words (`platform-upgrade` and the tag)
appended.

`$EVERMATTER_UPGRADE_DIR/live.json` holds the tag that the platform runs (`live_tag`) and when the command learned it
(`recorded_at`, UTC), and an approval card that a harness shows reads it. `card` writes it when the file is absent or
older than the newest platform Deployment record, and `apply` and `run` write it after each completed upgrade.

#### Plan the upgrade

1. Set `EVERMATTER_UPGRADE_END_COMMAND`, then run the plan.

   ```bash
   umask 077
   uv run --frozen python infra/scripts/platform_upgrade.py plan "$TAG"
   ```

   Set `EVERMATTER_PLATFORM_VALUES` to the reviewed private platform values path and `EVERMATTER_UPGRADE_DIR` to a private
   directory outside the repository. The plan reads both itself, so no shell guard stands before it: when one is unset, the
   plan ends the approval and stops with `settings: set <name>`.

   Expect the plan's path, its sha256 and these lines: `from`, `to`, `revision`, `changed objects`,
   `deferred to apply` (only when no DSN is set, because the pod schema check waits for the apply) and `undo`.
   The plan ends its approval. The `apply` needs a new one, or use `run`.
   A live release that Helm cannot read, such as an unreachable cluster, stops the plan at `review`
   with Helm's own error. Only Helm's `release: not found` reads as a first install.
2. Read the printed diff. Pass `--crossed <id>` and `--from <tag>` to the plan as the bullets below say.
   `apply` reads both from the plan.

The plan writes three files to `EVERMATTER_UPGRADE_DIR`:

- `plan-<tag>.json`, with these keys: `plan_version`, `tag`, `tag_commit`, `from_tag`, `live_tag`,
  `live_revision` (the Helm revision), `crossed`, `rollback_mode`, `values` (the path and sha256 of each
  values file), `dry_run_sha256`, `schema_check`, `live_values` and `undo`. `schema_check` holds the local check's
  result, or `deferred to apply` when no DSN is set.
- `plan-<tag>.json.sha256`, the plan file's sha256. `apply` checks the plan file against it. The approval comes before the
  plan and names no hash.
- `live-values-<tag>.yaml`, the live release's own values (`helm get values -o yaml`). It is evidence of what ran at
  plan time and restores nothing: `helm rollback` takes its values from the revision it restores. It holds secrets,
  so keep it at mode 0600 and out of tickets and chat.

The plan runs Helm's server-side dry run (`helm upgrade --install --dry-run=server`). In Helm 3.19.4, the version in
`infra/tool-versions.env`, the dry run returns before its first create or update, so it sends no write.
It renders the chart with each `lookup` resolved against the live cluster. It checks each object against the API
server's schema, and it refuses an object that exists outside this release.
The dry run runs no admission webhook and no ValidatingAdmissionPolicy. A refusal by Kyverno or by a policy still
shows only when the upgrade runs.
`dry_run_sha256` covers the dry run's manifest and hook manifests, with each Secret counted by its key names.
It leaves out Helm's timestamp, the chart and the values that Helm prints. The values files carry the Secret
content, and the plan hashes those files. A `helm template` render cannot serve here: the chart draws a Secret
value at random whenever `lookup` finds no Secret, so that render changes on every run.

`undo` holds the undo as text for a person: the exact `helm rollback` command, the platform Deployment record to
write again with its barriers, and what the rollback does to cellctl. Nothing runs it. The plan offers no undo in three
cases, and the text then says which:

- the upgrade crosses a `one-way` barrier. Fix forward, as "Cross the backup key conversion" says;
- the independent cell image floor is selected. See "Prepare the cell image floor";
- no platform Deployment record exists to write again.

To tell which mode a platform runs, read `rollback_mode` in the plan: `--atomic` allows the undo, and a value that
starts with `no --atomic` names the case. By hand, a set `CELLCTL_MINIMUM_QUALIFIED_RELEASE` in the `cellctl`
Deployment of `helm get manifest exomem-platform --namespace exomem-platform` means that the floor is selected.
An id in `barriers_crossed` of the newest platform Deployment whose entry in
`infra/contracts/upgrade-barriers-v1.json` has kind `one-way` means that the platform crossed one.
No command undoes an upgrade, and the upgrade command refuses a tag older than the live release.

#### Apply the plan

1. Set `EVERMATTER_UPGRADE_END_COMMAND` to the command that ends the approval. The apply refuses to start without it.
2. Run the apply with the plan's path, in the session's background mode. Add `--sha256 <hash>` to pin the hash of the plan that you read.

   ```bash
   uv run --frozen python infra/scripts/platform_upgrade.py apply "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/plan-${TAG}.json"
   ```

   The `:?` guard stops the shell before `apply` starts, and `apply` then prints no `approval:` line. When you approved,
   end the approval by hand first: `$EVERMATTER_UPGRADE_END_COMMAND platform-upgrade <tag>`.

   Expect `apply: the plan plan-<tag>.json (sha256 <hash>) holds; scope: platform-upgrade <tag>`, then the
   upgrade's output below.

An apply can take more than 10 minutes, so a foreground tool call can end before it does. Start it in the session's
background mode, so that it stays a child of the session. Never use `nohup`, `setsid` or `disown` on the local
machine: a detached apply outlives the session, and nothing then ends the approval when the session stops.
The operator kit runs `helm` detached on the server. A stop of the local command does not stop that Helm: it
keeps running. After any stop of the kit path, read `helm status exomem-platform --namespace exomem-platform`
before you do anything else.

The apply stops at the first difference and changes nothing until every check holds. In order, it checks:

- the plan file's sha256 against the hash that `plan` wrote, or against `--sha256`;
- `tag_commit` against the commit that the tag names now;
- the path and sha256 of every values file;
- the live revision and the live tag;
- the rest of the review again, which reads live state that no hash covers, and that `rollback_mode` is still the plan's;
- the sha256 of a fresh server-side dry run's manifest against `dry_run_sha256`.

A stop at one of these checks prints what differs, then `Nothing was changed`. Read a new
`card`, get a new approval, fix the cause and run the apply again, or run `plan` again when the plan no longer holds.
The apply runs the end command before that message, and prints whether the approval is ended. A plan file
that cannot be read, or that is not the one `plan` wrote, stops before the scope is set. It runs no end command and prints
the `approval:` line of "Approve one release", with `platform-upgrade <tag>` for the tag: end the approval by hand.

The apply sets `EVERMATTER_UPGRADE_SCOPE` and `BWS_PROD_SCOPE` to `platform-upgrade <tag>` in the environment of
every child process, from its first child process. After the checks hold, it runs the schema check in the cellctl pod
when no DSN is set, which still stops the apply before any change, and then the upgrade.
The apply is never detached: its commands stay children of the process that ran it.

The apply runs `EVERMATTER_UPGRADE_END_COMMAND` last, after a success or a failure, and first after a SIGTERM or a
SIGHUP. It appends the scope words (`platform-upgrade` and the tag) as arguments. The setting is split like a shell word list and run with no
shell. Use it to close the approval. It must return within 4 seconds. A SIGTERM or SIGHUP runs the end command at
once, before the command waits for anything, and waits at most 4 seconds for it. Then it sends SIGTERM to the running
child, waits at most 2 seconds, and exits with a non-zero status. A signal never sends SIGTERM to the end command.
It never sends SIGKILL, so a child that ignores SIGTERM keeps running after the command has gone. The command does not
wait for Helm to finish what it was doing, so after any stop read `helm status exomem-platform --namespace
exomem-platform` and `helm history` before you rerun anything.
A failure of the end command, or one that does not return in time, prints `the approval may still be open` on
standard error and never changes the apply's exit code, so read the apply's last lines.

#### Undo an upgrade

No command undoes an upgrade. A rollback that stops half-way leaves a release that only a person can repair, so the
plan holds the undo as text: `jq -r .undo "$EVERMATTER_UPGRADE_DIR/plan-<tag>.json"` prints it. Use it when the plan
offers an undo and the platform has to go back, for example after a failed canary. The undo changes the platform and its
Deployment record only. It does not move cells back.

The undo restores cellctl. `helm rollback --wait` three-way-merges the cellctl Deployment, and the chart renders its
replica count (`cellctl.replicas`), so the rollback sets cellctl back to that count and waits for it. The old cellctl
then resumes moving cells toward the release that the fleet targets. A hold that you set before the rollback does not
survive it.

Do not roll back to a cellctl from before the longer liveness timing while a cell holds an upgrade. That cellctl
writes the earlier timing into the cell's pod template on its next pass. The pod that is rebuilding the catalogue then
belongs to an earlier revision, so the old cellctl reads no rebuild progress from it. Past
`cellctl.upgradeReadyDeadlineMinutes` it restores the cell and pauses the rollout, although the pod never restarted and
the rebuild could have finished. Step 5 therefore checks for such a cell. Two cases are outside its check:

- A cell in a forward-only hold carries the upgrade hold too. It is stopped and waits for a person, so a rollback does
  not cut a rebuild short, and the command leaves it out. "End a forward-only hold" ends it.
- When a platform upgrade fails, Helm's own `--atomic` rollback runs without this check. It can do the same to a cell
  that the new cellctl moved to its target in those minutes. Read the rollout view after such a failure.

After a rollback to such a cellctl, expect one restart outside its window for each cell that already has the longer
timing. The old cellctl renders the earlier timing with its next full apply, for example at the hourly backup.

Steps 3 to 10 hold an approval that no command ends for you. Every stop in steps 4 to 9 ends the approval first: run
`$EVERMATTER_UPGRADE_END_COMMAND platform-upgrade <tag>`, as step 10 says, and then stop.

1. Read what the cells run. `cloud-deploy` has already set the fleet's cell image to the new release, and Substrate
   refuses an older cell image (`NOT_NEWER`). The next `cloud-deploy` run is for the newest release, and it stops at
   `CELL_IMAGE_CURRENT` because the fleet already targets that release. Read the rollout view, as step 1 of "Read and
   clear a paused rollout" says, and note `release`, `cell_image`, `paused` and `canary_on_target`.
2. Decide whether to undo. A canary timeout or a pause can come from the cell release, so the platform may not be the
   cause. If you cannot make the cells safe for the old platform, do not undo. Fix forward with a new release.
3. Run `card <tag>` for the upgrade's tag. It says that the platform already runs that tag, and that the approval covers
   this undo or a rerun of `run <tag>`. Use it for the undo only. Get a new approval of `platform-upgrade <tag>`. In the shell that runs the next steps,
   set `EVERMATTER_UPGRADE_SCOPE` and `BWS_PROD_SCOPE` to `platform-upgrade <tag>`, as `plan` sets them for its children.
4. Read the live release. Its `version` must be above the plan's `live_revision`, and its description must name the
   plan's tag. When Helm's own `--atomic` rollback has run, end the approval as step 10 says, then stop: the platform
   already runs the previous release.

   ```bash
   helm status exomem-platform --namespace exomem-platform -o json
   ```

5. Check that no cell upgrades, stop cellctl, check again, then roll back.
   1. List the cells that hold an upgrade. The command must succeed and print nothing, not even an error:

      ```bash
      set -o pipefail
      kubectl get statefulsets --all-namespaces -o json | jq -r '.items[] | .metadata
        | select(.annotations["exomem.io/hold"] == "upgrade" and .annotations["exomem.io/upgrade-phase"] != "forward-only-held")
        | .namespace'
      ```

      When it prints a cell, end the approval as step 10 says and wait. Start again at step 3 when it prints none.
   2. Stop cellctl, so that no upgrade starts between the check and the rollback, and wait until its pod is gone:

      ```bash
      kubectl -n exomem-cloud scale deployment/cellctl --replicas=0
      kubectl -n exomem-cloud wait --for=delete pod -l app.kubernetes.io/name=cellctl --timeout=120s
      ```

      `no matching resources found` also means that the pod is gone. Until cellctl runs again, cells keep serving, but no backup, upgrade, restore, relocation or change to a cell
      starts or continues, and cellctl sends no alert.
   3. Run the command of the first check again. When it prints a cell, an upgrade started before cellctl stopped: scale
      cellctl back to `cellctl.replicas` (1 by default), so that the upgrade can finish, then end the approval and wait
      as above.
   4. Roll back to the plan's `live_revision`, in the session's background mode: the rollback can take 10 minutes. It
      starts cellctl again, because it writes the chart's replica count over the 0.

   ```bash
   PLAN="${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/plan-${TAG}.json"
   helm rollback exomem-platform "$(jq -r .live_revision "$PLAN")" --namespace exomem-platform --wait --timeout 10m
   ```

6. Read the live release again with the command of step 4. Expect `status` `deployed` and the description
   `Rollback to <live_revision>`, and one ready replica of cellctl. After a failure or a timeout, read `helm history` and
   the pods' events, and check that cellctl does not stay at 0 replicas. Repair the
   release by hand, and go on only when Helm runs the previous tag. When the repair fails, end the approval as step 10
   says, then stop.
7. Only when step 6 read `deployed` with `Rollback to <live_revision>`, write the platform Deployment record, because
   `cloud-deploy` reads the newest successful record. Follow step 5 of
   "Record the platform Deployment" under "Manual fallback". Set `TAG` to the plan's `live_tag`, the tag that you roll
   back to, and `CROSSED` to the barriers that the plan's `undo` text names. Skip the other steps there:
   nothing needs a `cloud-deploy` dispatch after an undo.
8. Run `card` for the tag of the upgrade. It rewrites `live.json` from the new record, because the record is newer
   than the file. The card reads as an upgrade card again: approve nothing from it.
9. Read the rollout view again, and decide on the cells. To stop them, scale `cellctl` to 0 again: the only documented
   hold is `kubectl -n exomem-cloud scale deployment/cellctl --replicas=0`. No operator command sets a rollout pause:
   `cellctl` pauses the rollout itself when an attempt fails. Note the replica count first. Cells keep serving, but no
   backup, upgrade or relocation starts until you scale `cellctl` back.
10. End the approval: run `$EVERMATTER_UPGRADE_END_COMMAND platform-upgrade <tag>`, with the tag of the upgrade. Run it
    also when a step from 4 to 9 stops you. Then run `unset EVERMATTER_UPGRADE_SCOPE BWS_PROD_SCOPE` in that shell, so that no
    later command in it carries the scope.

Expected result: Helm runs the previous tag at a new revision whose description reads `Rollback to <live_revision>`, the
newest platform Deployment record names that tag, and the next `plan` needs no `--from`.

#### Run the upgrade in one command

`run` holds one approval from its first child process to the end of its apply, so that nobody approves between the steps.
It ends the approval when the apply returns, before it waits for the canary. Three facts bound it:

- The approval covers the plan and the apply. The plan's reads set no timeout and are unmeasured. The apply takes
  Helm's 10-minute timeout and up to three waits of 3 minutes each for the CSI node rollout, cellctl and the gateway.
- The canary wait reads only GitHub, and it ends at 100 minutes, because a scheduled run that holds the workflow can
  run for 90 minutes. It runs after the approval has ended, and no child process of the wait carries the scope.
- The end command runs once, when the apply returns, whatever the apply's result.

1. Set `EVERMATTER_UPGRADE_END_COMMAND`, then run it in the session's background mode. Pass `--crossed <id>` and
   `--from <tag>` as for the plan.

   ```bash
   uv run --frozen python infra/scripts/platform_upgrade.py run "$TAG"
   ```

   Expect the plan's output, `apply: the plan ... holds`, the upgrade's output, `approval: the approval is ended`, and then
   `canary: cloud-deploy run <id> ended <conclusion>, stop <code>: passed`.

In order, `run` does these steps:

1. It writes the plan, then stops when the platform runs another tag than the newest platform Deployment records, which is the tag that the card showed.
   Pass `--from <tag>` when you mean the tag that Helm reports.
   It also stops, with or without `--from`, when the plan's `rollback_mode` contradicts the undo line that the card gives
   for the recorded tag. It names both modes and the record: the card reads the newest record, so `--from` does not change
   its line, and its reading of the cell image floor differs from the render. It changes nothing then. A card that said
   "unchecked", a first install and the tag that the platform already runs are exempt, because the card claimed nothing
   about the undo.
2. It applies that plan: every check of "Apply the plan" runs again, and the upgrade follows. A verify, record or dispatch
   step that fails after Helm applied the release ends `run` with exit 1. It prints the error, the tag that the platform now
   runs, that no canary started, and the plan's undo text.
3. When the apply succeeded, it ends the approval and prints `the approval is ended`. Then it waits for the `cloud-deploy`
   run that the upgrade dispatched, up to 100 minutes. The dispatch prints no run id,
   so `run` takes the newest `workflow_dispatch` run on `main` whose id is above the newest one before the dispatch.
   A read of the run list or of the log that fails, or gives no answer in 60 seconds, is read again up to 5 times in a row, 30 seconds apart. When the run
   has not ended after 100 minutes, or a sixth read in a row fails, `run` exits 1 and prints that the platform runs `<tag>`, that
   the canary outcome is unknown, and the plan's undo text. Read the run on GitHub.
4. It reads the stop code in the last `cloud-deploy:` line of that run's log, the line `cloud_deploy.py` prints. A run that
   ended in success with `CANARY_ON_TARGET` passes, and `run` exits 0.
5. A run that failed with `CANARY_WAIT_TIMEOUT` or `ROLLOUT_PAUSED` did not take the canary. The cause can lie in the
   platform or in the cell release. `run` exits 1, prints that the platform runs the new tag, and prints the plan's
   undo text. It undoes nothing. Read "Undo an upgrade" before you run its rollback. A paused
   rollout stays paused until a person clears it: follow "Read and clear a paused rollout".
6. Any other result says nothing about the canary: a cancelled or replaced run, a registry, Substrate or attestation
   failure, an unreadable log, or a success that checked no canary, such as `CELL_IMAGE_CURRENT`, where the fleet already targets
   the image. `run` exits 1 and says that the canary outcome is unknown (for `CELL_IMAGE_CURRENT`, that no canary ran), with
   the tag that the platform runs and the undo text. Read the run, then decide whether the canary failed.
7. The end command ran once, when the apply returned, whichever way it returned. A run that stops before the wait ends
   the approval first, and no wait follows it.

A SIGTERM or SIGHUP before the wait or during the apply runs the end command first and exits with a non-zero status, as
"Apply the plan" says. The same signal during the wait ends nothing, because the approval has ended: `run` stops
its `gh` children, prints that the canary outcome is unknown, the tag that the platform runs and the plan's undo text, and
exits with a non-zero status. It undoes nothing. `plan` and `apply` stay available for a rerun by hand, each with a
new approval.

#### What the plan reads from the cluster

The plan runs under the same scope as the apply, and the scope grants the write verbs. It runs no `kubectl exec`.
What the plan reads, in the order that the review uses them:

1. Helm's release storage in `exomem-platform` (`helm status`, `helm get manifest`, `helm get values`, and the
   release history that `helm upgrade` reads): `get` and `list` on `secrets`. These Secrets hold the release's
   private values, so the credential reads them.
2. The release's admission checks, when its render selects a floor or the release verifier: `get` on
   `validatingadmissionpolicies` and `validatingadmissionpolicybindings`, and `get` on `cellimagequalifications`
   and `cellimagerepositorysets` in `exomem-release-policy`. The check of cellctl's `Localhost` seccomp profile also
   needs `list` on `nodes`.
3. The server-side dry run: `get` on every kind that the chart renders, to find an object that exists outside the
   release, and `get` for the chart's `lookup` calls. Those are the ConfigMap `exomem-media-edge-active-set` in
   `exomem-cloud`, the observability state ConfigMaps in `exomem-platform`, and with `operatorDeploy.enabled` the
   Kyverno webhook configurations and the Secret `kyverno-generate-provenance`. Helm also reads the API server's
   discovery and OpenAPI documents, which every authenticated client may read.
4. The schema check, only when `EVERMATTER_CELLCTL_DSN` is set. It reads the control database with that role and
   needs no cluster access. Without the DSN, the plan records `"schema_check": "deferred to apply"`.

The plan reads GitHub too: `gh` reads the repository's Deployments, and `git fetch origin tag` runs when the checkout lacks the tag.

`apply` also uses these, and the scope covers them:

- Write verbs (`create`, `update` and `patch`) on every kind that the chart renders, for the upgrade, and for the
  rollback of "Undo an upgrade".
- With no DSN, `get` on `deployments` and `pods` plus `create` on `pods/exec` in `exomem-cloud`, for the schema
  check in the live cellctl pod. It runs the tag's code in that pod.

No credential narrower than the scope is built for the plan alone.

Known debt: Helm keeps its release records as Secrets, so the plan needs read access to Secrets in the release namespace. A later change can narrow that read.


#### All steps, and the original form

The steps and the one-process form share these rules:

- The command reads the live release's tag from the Helm release description it writes on every
  upgrade (`platform-v<tag>`). A platform it has not upgraded yet needs `--from <tag>` once.
- A barrier is open when it lies after the live release and at or below the tag, or when it is
  at or below the tag and the newest successful platform Deployment does not record it. An open `platform` barrier needs its runbook step done first,
  then `--crossed <id>`; a `one-way` barrier removes `--atomic` for that upgrade.
  Append one `--crossed` argument with the barrier ID for each completed runbook step.
- An open `cell` barrier accepts `--crossed <id>` too: only a platform Deployment's
  `barriers_crossed` records a crossing, and `cloud-deploy` stops on an unrecorded entry of either
  scope. Record it here once its runbook step is done; the command prints a note while one is open.
- A secret-contract change with no barrier entry stops the command and names the omission.
- A `Localhost` cellctl seccomp profile with no Ready, schedulable node that matches cellctl's node selector stops the command at
  `cellctl-seccomp`. Follow "Run cellctl under its seccomp profile".
- On success it records the platform Deployment and dispatches `cloud-deploy`; on a failed
  upgrade it records `failure` and dispatches nothing.

Expected result: the command prints `recorded the platform Deployment for <tag>` and
`dispatched cloud-deploy.yml on main`, and the next `cloud-deploy` run ends with
`cloud-deploy: CANARY_ON_TARGET` or `cloud-deploy: CELL_IMAGE_CURRENT`. While the rollout is paused, the run ends with
`cloud-deploy: ROLLOUT_PAUSED <code>`; follow "Read and clear a paused rollout".

### Cross the backup key conversion

**Warning:** an upgrade that moves cellctl from before 0.147.0 to 0.147.0 or later starts the conversion of each
cell's backup key. Neither `helm rollback` nor `--atomic` undoes a converted cell.

The conversion runs on a cell's first manifest apply after the upgrade. cellctl makes a per-cell root key and wraps
it under the backup master key. It then wraps the cell's backup key under that root and sets `backup_key_version`
to 1. The code is `_resolve_secret_material` in `infra/cellctl/src/cellctl/reconcile.py`. The backup key does not
change, so the backup repositories stay readable. A cellctl before 0.147.0 unwraps `backup_key_wrapped` with the
backup master key, so it cannot unwrap a converted cell. A rollback restores that older cellctl but not the
control database. The safe undo is to fix forward: correct the cause and run the upgrade again.

A deleted cell does not convert. On its first pass, cellctl 0.147.0 or later erases the wrapped keys of each
deleted cell (`retire_content_keys` in `infra/cellctl/src/cellctl/db.py`). A stopped cell converts when it next starts.

If the upgrade crosses 0.147.0, do "Before the upgrade", then run the upgrade — the command with
`--crossed backup-key-conversion`, or "Manual fallback" — then "After the backup key conversion".
Do "If the upgrade fails" only after a failure.

#### Before the upgrade

1. Run this read-only query as the cellctl database role.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'exomem_cloud_cells' ORDER BY column_name"
   ```

   Expect every name in `CELL_COLUMNS` in `infra/cellctl/src/cellctl/db.py`. The information schema lists only the columns
   that the role can read. A missing name means that a Substrate migration is pending: stop.
2. Save a temporary copy of the backup key columns of each cell that is not deleted.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --csv --command "SELECT cell_id, backup_key_wrapped, backup_key_version, cell_root_key_wrapped, cell_root_key_version FROM exomem_cloud_cells WHERE desired_state <> 'deleted' ORDER BY cell_id" > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/cell-keys-before.csv"
   ```

   Expect one row for each cell that is not deleted, with `cell_root_key_wrapped` empty on every row.
   The copy holds wrapped keys: keep it private, and never print, commit or send it.
   It is evidence for a repair, not an undo. "After the backup key conversion" deletes it.
3. Note the number of the current revision. It is the rollback target.

   ```bash
   helm history exomem-platform --namespace exomem-platform --max 1
   ```

   Expect one row, with the status `deployed`.
4. Note the time of the copy as `date -u +%FT%TZ` prints it. "After the backup key conversion" uses it.
5. The upgrade must run without `--atomic`: pass `--crossed backup-key-conversion` to the command and it
   drops `--atomic` itself, or drop it in the manual fallback's command. A failed wait then leaves the new
   cellctl running.

#### If the upgrade fails

The upgrade can fail at its apply or at its wait. Either way, the new cellctl can still run and convert cells.

1. Stop cellctl, so that no cell converts during the count.

   ```bash
   kubectl --namespace exomem-cloud scale deployment/cellctl --replicas=0
   ```

2. List the cellctl pods. Expect `No resources found`. If a pod remains, run this step again.

   ```bash
   kubectl --namespace exomem-cloud get pods --selector app.kubernetes.io/name=cellctl
   ```

3. Count the converted cells.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT count(*) FROM exomem_cloud_cells WHERE cell_root_key_wrapped IS NOT NULL"
   ```

4. If the count is 0, roll back to the revision that you noted in step 3 of "Before the upgrade".

   ```bash
   helm rollback exomem-platform <revision> --namespace exomem-platform
   ```

   Expect `Rollback was a success!`
5. After the rollback, run the count of step 3 again. Expect 0. If it is above 0, do step 8.
6. If the count is 0, delete the temporary copy. Nothing converted, so the copy has no use.

   ```bash
   rm "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/cell-keys-before.csv"
   ```

7. After the rollback, list the cellctl Deployment.

   ```bash
   kubectl --namespace exomem-cloud get deployment/cellctl
   ```

   If it shows 0 replicas, scale it to 1.

   ```bash
   kubectl --namespace exomem-cloud scale deployment/cellctl --replicas=1
   ```

8. If a count is above 0, fix forward and never roll back. Correct the cause, then run the upgrade again
   without `--atomic` (`--crossed backup-key-conversion` on the command, or the manual fallback's variant).

Expected result: after a rollback, the count is 0, the copy is gone and the old cellctl runs. Stop the
change there, find the cause and start again from "Before the upgrade".
After a fix forward, the upgrade ends without an error.

### Manual fallback

Use the platform upgrade command when enabling or running the independent image floor. If the command fails, correct the cause before continuing.

For legacy image admission, use these manual steps when the platform upgrade command cannot run or a review step needs a hand check. An upgrade that crosses 0.147.0 also needs "Cross the backup key conversion" above.

Helm loads the chart's own `values.yaml` as the defaults, so pass only the private values file and then the key retention render.
The commands below pass the render through `retention`, which stays empty when `EVERMATTER_KEY_RETENTION_VALUES` is unset.
A cell deleted before the next upgrade with the render then gets no key-expiry date.
Do not add `--values infra/helm/platform/values.yaml`. That second pass turns the default
`cellStorage.local.maxCellGib: null` into a deleted key, and the schema then refuses the render with
`missing property 'maxCellGib'`.

#### Review the release

Run these steps before every upgrade. `EVERMATTER_UPGRADE_DIR` is a private directory outside the repository.
A render holds the private values, so keep it out of tickets and chat.

```bash
: "${EVERMATTER_PLATFORM_VALUES:?set the reviewed private platform values path}"
: "${EVERMATTER_UPGRADE_DIR:?set a private upgrade directory outside the repository}"
umask 077
retention=()
if [ -n "${EVERMATTER_KEY_RETENTION_VALUES:-}" ]; then retention=(--values "$EVERMATTER_KEY_RETENTION_VALUES"); fi
```

1. Build the chart dependencies. The script registers each chart repository, then runs `helm dependency build`.

   ```bash
   uv run --frozen python infra/scripts/helm_dependencies.py infra/helm/platform
   ```

   Expect one archive in `infra/helm/platform/charts/` for each dependency in `Chart.yaml`.
   A missing archive stops every render, even for a dependency that is off.
2. Render the new release without the cluster. `--no-hooks` leaves out the hook objects, which `helm get manifest` never holds.

   ```bash
   helm template exomem-platform infra/helm/platform --namespace exomem-platform --no-hooks \
     --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" "${retention[@]}" > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/new.yaml"
   ```

   Expect no error. A schema error names the key to change.
3. Save the manifest of the live release.

   ```bash
   helm get manifest exomem-platform --namespace exomem-platform > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/live.yaml"
   ```

4. Compare the two manifests. Name each added, removed or changed object, and each workload whose pod template changes.

   ```bash
   diff -u "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/live.yaml" "${EVERMATTER_UPGRADE_DIR}/new.yaml"
   ```

   Expect only changes that the release should make. `helm template` cannot read the cluster, so its render can add
   the scheduler's state ConfigMaps that the live release omits. Accept only those extra objects.
5. Run a server-side dry run of the upgrade. It prints the whole render, so write the output to the private directory.

   ```bash
   helm upgrade --install exomem-platform infra/helm/platform --namespace exomem-platform \
     --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" "${retention[@]}" --dry-run=server > "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/dry-run.yaml"
   ```

   Expect no error. A `lookup` check or an ownership conflict names the object.

Expected result: the render has no error, the diff holds only the changes that the release should make,
and the dry run ends without an error.

#### Upgrade the release

1. Apply the namespaces.

   ```bash
   helm template exomem-platform infra/helm/platform --namespace exomem-platform \
     --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" "${retention[@]}" --show-only templates/namespaces.yaml | kubectl apply -f -
   ```

2. With legacy image admission and no backup key conversion, upgrade the release and expect Helm to complete.

   ```bash
   helm upgrade --install exomem-platform infra/helm/platform --namespace exomem-platform \
     --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" "${retention[@]}" \
     --atomic --wait --timeout 10m
   ```

3. If the upgrade crosses the conversion, run this command instead. It has no `--atomic`.

   ```bash
   helm upgrade --install exomem-platform infra/helm/platform --namespace exomem-platform \
     --values "${EVERMATTER_PLATFORM_VALUES:?set EVERMATTER_PLATFORM_VALUES}" "${retention[@]}" \
     --wait --timeout 10m
   ```

Expected result: Helm prints `Release "exomem-platform" has been upgraded.` Then run "Verify" below.

Do not run this upgrade while a cell restore runs
([cloud-operator-restore.md](cloud-operator-restore.md)).

A cellctl release can change the pod template it renders for a backup Job.
The release that lets a local cell's backup Job tolerate its node's cordon is
one. A backup Job that is still running cannot take the new template, because
Kubernetes refuses any change to a Job's template. cellctl then parks that
cell's apply once and retries it after its backoff, and the cell keeps
serving. With local storage enabled, every local cell whose hourly backup runs
during the upgrade parks once. Expect it; it needs no action.

The cellctl release that splits an export into a pause, a pack and an upload
runs the pause with the cell's own image. Until the rollout reaches a cell,
each export of that cell fails with `EXPORT_FAILED`. The owner retries it
after the rollout.

#### Verify

```bash
kubectl -n exomem-cloud wait --for=condition=Available deployment/cellctl --timeout=180s
kubectl -n exomem-cloud wait --for=condition=Available deployment/exomem-cloud-gateway --timeout=180s
kubectl -n exomem-platform get cronjob \
  exomem-hosted-scheduler-exomem-access-delivery exomem-hosted-scheduler-exomem-reconcile \
  -o jsonpath='{range .items[*]}{.metadata.name} suspend={.spec.suspend}{"\n"}{end}'
kubectl get storageclass exomem-cloud-encrypted
```

Both scheduler CronJobs must print `suspend=false` while Cloud is enabled.

#### Record the platform Deployment

The `cloud-deploy` workflow sets a release's cell image only when the platform runs that release's chart and
controller. A GitHub Deployment in the `cloud-platform` environment records which release the platform runs.
Record one after each successful upgrade.

The workflow reads only the newest successful platform Deployment. So each Deployment lists every barrier entry
crossed so far, not only the entries that its own upgrade crossed.

1. Set the release tag that you upgraded to, for example `TAG=v0.171.0`.
2. If this is the first platform Deployment, list every barrier entry at or below the live release as crossed:

   ```bash
   CROSSED=$(jq -c --arg v "${TAG#v}" '[.barriers[] | select((.version | split(".") | map(tonumber)) <= ($v | split(".") | map(tonumber))) | .id]' infra/contracts/upgrade-barriers-v1.json)
   ```

3. Otherwise, read the list from the newest successful platform Deployment:

   ```bash
   PREVIOUS=$(for id in $(gh api "repos/substrate-systems/evermatter/deployments?environment=cloud-platform&per_page=20" --jq '.[].id'); do if [ "$(gh api "repos/substrate-systems/evermatter/deployments/$id/statuses?per_page=1" --jq '.[0].state')" = success ]; then gh api "repos/substrate-systems/evermatter/deployments/$id" --jq '.payload | if type == "string" then fromjson else . end | .barriers_crossed // [] | tojson'; break; fi; done)
   ```

4. After you did each entry's runbook step, add the entries that this upgrade crossed. With none, use `'[]'`:

   ```bash
   CROSSED=$(jq -cn --argjson previous "$PREVIOUS" --argjson new '["secret-matrix-0.172.0"]' '$previous + $new | unique')
   ```

   The command prints an error when `PREVIOUS` is empty. Then no successful Deployment exists, and step 2 applies.
5. Create the Deployment and mark it successful:

   ```bash
   id=$(jq -n --arg ref "$TAG" --argjson crossed "$CROSSED" '{ref: $ref, environment: "cloud-platform", auto_merge: false, required_contexts: [], payload: {barriers_crossed: $crossed}, description: "Platform upgrade"}' | gh api repos/substrate-systems/evermatter/deployments --input - --jq .id) && gh api "repos/substrate-systems/evermatter/deployments/$id/statuses" -f state=success --jq .state
   ```

6. Start the workflow on `main`, so that it sets the release's cell image:

   ```bash
   gh workflow run cloud-deploy.yml --ref main -R substrate-systems/evermatter
   ```

Expected result: step 5 prints `success`, and the next `cloud-deploy` run ends with `cloud-deploy: CANARY_ON_TARGET`
or `cloud-deploy: CELL_IMAGE_CURRENT`. While the rollout is paused, the run ends with `cloud-deploy: ROLLOUT_PAUSED <code>`;
follow "Read and clear a paused rollout".

If the upgrade failed, record nothing: the newest successful Deployment keeps naming the release the platform runs.

## Cell releases

Each release that succeeds on its tag starts the `cloud-deploy` workflow
(`.github/workflows/cloud-deploy.yml`). The workflow verifies the cell image's attestation and sets it as
Substrate's `cell_image` with the deploy token. cellctl then rolls the canary at once, and every other cell in its
own upgrade window. The workflow never clears a pause and never sends a release older than the fleet's. Its log prints codes only.

### Build a catalogue before the cell stops

`cellctl.cataloguePrewarm` defaults to `false`. With this flag off, cellctl schedules no catalogue build Jobs and keeps ordinary upgrade timing.
Release the cell image with the narrow builder and boot adoption before enabling scheduling. Rehearsal and rollout remain separate acceptance work.

When enabled, cellctl starts a build Job from the target image when a running candidate's upgrade window opens.
The scheduler places it beside the serving pod with required pod affinity. Each cell gets one extra quota slot; each node admits one build at a time.
`cellctl.catalogueBuildResources` and `cellctl.catalogueBuildTimeoutSeconds` hold the build's resource profile and timeout; `values.yaml` gives the defaults and the measurements behind them.
**The platform upgrade that brings the 256 MiB request, the 1536 MiB limit and the 3000 s timeout stops at the barrier `catalogue-build-profile`.** The memory limit is unproven above the rehearsed vault size. Do one of these, then pass `--crossed catalogue-build-profile`:

- Complete task 3.4 of `warm-cell-catalogue` for this release: every `catalogue-prewarm` rehearsal that it names has passed.
- Keep `cellctl.cataloguePrewarm: false` in the private values for this upgrade. The cells then rebuild while they are stopped. Complete task 3.4 before you turn the flag on.

The timeout is the hour's window less `cellctl.upgradeWindow.forceMinutes`; change the two together. A build that needs longer gives no benefit: the cell's own upgrade ends it and the cell rebuilds while it is stopped.
The build's memory request is small, so a node whose cells reserve most of its memory can often still take it. A backup Job that runs at the same time can leave it unplaced. Its limit is higher, and page cache fills most of the difference.
Keep that limit below the memory that every node has available while its cells serve. Before you raise it or add cells to a node, compare it with `MemAvailable` in the node's `/proc/meminfo` at a busy hour. A build that needs more than its limit is then killed alone: it counts as failed, is not repeated in that window, and leaves nothing for the cell to adopt.
When a node itself runs out of memory, the kernel kills the process whose resident memory is furthest above its pod's request. K3s sets no memory eviction, so the kubelet does not act first. The victim need not be the build: a cell further above its own request goes first. A killed build ends in a cold rebuild at the upgrade.

A running build includes image pull after the scheduler binds its pod. A build that no node has taken defers its own cell's idle attempt for at most 5 minutes after its creation.
After that the attempt goes on without it. An attempt also goes on, without a wait, when another cell's build holds the node's one build slot or another cell's stop reserves the node.
Cellctl logs `cell <cell id> has no finished catalogue build (<outcome>)` once per window for every outcome except `succeeded`. `cloud-catalogue-build-missed` fires while that cell upgrades, once its target's readiness answer shows a catalogue rebuild. An upgrade that needs no new catalogue can log an outcome, but shows no rebuild and raises no alert, apart from a short start-up catch-up that reads as one.
Two rebuilds raise no such alert: one whose cell never had a build, and one whose build succeeded but whose start-up did not adopt the copy. The alert's row in "Respond to a release or rollout alert" says how to find them.
Build activity defers the idle stop before the final force minutes, which still default to 10.
The canary and disabled-window rules remain unchanged; an immediate attempt may have no build opportunity.
Build activity reduces attempts per window hour; `config.upgrade_concurrency_per_node` limits attempts independently on each node.
Before a serving stop or replacement, cellctl also cancels other cells' unfinished, unbound builds targeting that node.
Each cancellation uses its own cell's window record. The stop waits until a later census shows no waiting builds on that node.
Bound builds on other cells continue, including bound, terminating pods. A stopped cell uses its volume node when its serving pod is absent.
Cells with desired state `running` or `read_only` reserve nodes only during holds or pending starts that stop or replace serving pods.
Hourly snapshot backups and snapshot-backup holds do not reserve nodes against new builds. A fresh build gets one pass to bind before another cell's stop cancels it.

Cellctl cancels unfinished builds on timeout, pause, target change, window closure or flag disable.
Pending backups, imports, exports, row changes and digest changes take precedence over a build.
The cancellation record in `exomem.io/catalogue-build-cancelled` prevents another build for that target in the same window, including after controller restarts.
Enabling, disabling or retuning the build profile does not change serving pod templates or restart the fleet.
When an attempt becomes due, cellctl starts its existing hold clock and deletes the build Job with foreground propagation.
It waits until the Job and all its pods disappear before stopping the serving pod. `exomem.io/catalogue-build-outcome` holds the build's outcome; the alert's row in "Respond to a release or rollout alert" explains each one.
Cellctl records `exomem.io/catalogue-build-job` before Job creation and clears it only after the Job and its pods disappear.
A disabled controller reads build inventory only while this current Job record remains; historical outcomes add no upgrade dependency.
The backup and stall deadlines remain unchanged. An unavailable, cancelled or invalid staged copy keeps the cold-rebuild fallback.

Tenant-locked cells skip the build, including while unlocked. The build never joins the custody key channel.
The skip reads the custody mode, not the current unlock state. Non-running cells also skip it.
The narrow builder exits successfully in store mode; store-mode cells keep their existing boot path.

The build holds one stable lock while it removes superseded staged copies and builds its target.
At boot, the replacement validates staged copies read-only and installs a match through the existing whole-set SQLite publication path.
Ordinary restart reconcile handles subsequent vault edits. Boot removes every unadopted staged copy, including matching duplicates.
For a planned replacement, cellctl ends build pods before the stop. After a crash, the staged-build lock makes boot decline adoption while a builder survives.
Released temporary-file locks permit boot cleanup without an age delay.
Every restic backup excludes staged and temporary catalogue families, with SQLite sidecars, only under the external state directory.
Vault notes and the live catalogue stay in the backup.

### Enable the workflow

Do these steps once, after Substrate has shipped the image history and you have run its seed again
(Substrate's Cloud operations runbook, "Seed the image history"). These are live settings of the repository.

1. Create the `cloud-deploy` environment, with a branch policy:

   ```bash
   echo '{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}' | gh api -X PUT repos/substrate-systems/evermatter/environments/cloud-deploy --input -
   ```

2. Admit only `main`:

   ```bash
   gh api repos/substrate-systems/evermatter/environments/cloud-deploy/deployment-branch-policies -f name=main -f type=branch
   ```

3. Add the deploy token. Paste it at the prompt:

   ```bash
   gh secret set EXOMEM_DEPLOY_TOKEN --env cloud-deploy -R substrate-systems/evermatter
   ```

4. Add the alert receiver URL that carries the `cloud-deploy` capability. Paste it at the prompt:

   ```bash
   gh secret set EXOMEM_CLOUD_DEPLOY_ALERT_URL --env cloud-deploy -R substrate-systems/evermatter
   ```

5. Set Substrate's public origin. Load it into `EVERMATTER_SUBSTRATE_URL` first, as an `https://` URL:

   ```bash
   gh variable set EXOMEM_SUBSTRATE_URL --env cloud-deploy --body "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" -R substrate-systems/evermatter
   ```

6. Optional: set the poll interval and timeout in seconds. The defaults are 30 and 3600.

   ```bash
   gh variable set CLOUD_DEPLOY_POLL_INTERVAL_SECONDS --body 30 -R substrate-systems/evermatter && gh variable set CLOUD_DEPLOY_POLL_TIMEOUT_SECONDS --body 3600 -R substrate-systems/evermatter
   ```

7. Check the branch policy:

   ```bash
   gh api repos/substrate-systems/evermatter/environments/cloud-deploy/deployment-branch-policies --jq '.branch_policies[].name'
   ```

Expected result: step 7 prints only `main`.

To stop the automation, delete `EXOMEM_DEPLOY_TOKEN` from the environment. The workflow then prints
`cloud-deploy: CLOUD_DEPLOY_NOT_CONFIGURED` and sets nothing.

### Create new cells in the vault store

Two values in `cellctl` let a new cell start in the vault store. Each needs `cellctl.storeBackupChecks: true`:

- `storeCreationAllImages: true` lets every image create a store. A release then needs no change here, and the list has no
  effect. Set it once the fleet image, the last good image and every pin of a new cell hold the creation record. A
  cellctl image from before this value ignores it. Leave at least one digest in the list: such a cellctl then lets a new
  cell wait, and does not start it on files.
- `storeCreationImages` names single image digests, for a trial. A new cell on another image waits with
  `STORE_CREATION_IMAGE_REQUIRED`, also after a release changes the fleet image.

An image from before the creation record starts the cell on files. The cell is then not ready, and its row reports
`STORE_CREATION_WRONG_MODE`.

By default, `storeCreationAllImages` is `false` and the list is empty, and new cells start on files. To turn creation off
again, set both values back. A new cell whose first pod does not exist yet then starts on files, and a cell that reports
`STORE_CREATION_WRONG_MODE` becomes ready on files. Neither gets a new grant later. A new cell whose first pod exists and
has not finished its first start waits until creation is on again. Cells already in the store stay there.

cell-init records the creation in `/data/cell-init/store-creation.json` on the cell's volume, outside the backup. A killed
creation finishes at the next start.

When cell-init refuses a start, its container prints one JSON line with the step and the code. The cell's row and the
container's termination message do not show these codes. Read the line:

```bash
kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE to exo-cell-ID or evm-cell-ID}" logs cell-0 --container cell-init
```

For every code, keep the volume: it can hold a person's pages. Before a restore, look for saves that are newer than the
backup, in the vault's files, in the store under `/data/host` and in `/data/.restore-prior-*`. The restore moves the
volume's contents into such a prior folder. Compare the newest pages before you remove one.

| Code | Cause | Step |
|---|---|---|
| `CELL_STORE_LOST` | The cell was created in the store, and its volume holds no vault. A cell with a local volume and a recorded backup reports `CELL_INIT_EMPTY_VOLUME_REFUSED` instead | Leave the creation record in place: without it, the cell can start with an empty vault. Restore the cell from its backup. Without a backup, look for an earlier volume of the cell first |
| `VAULT_STORE_ELSEWHERE` | The vault is there and its store is gone | Restore the cell from its backup |
| `CELL_STORE_CREATION_INVALID` | The creation record cannot be read, or names another cell | Check that the volume belongs to the cell. A restore does not replace the record. Only when the volume is the cell's own and holds its vault: remove the record and restart the cell. The vault itself says whether it is in the store |
| Any other code at the step `vault_store` | The vault's store did not open, or a creation stopped before the vault was in the store | Repair the cause that the code names, and restart the cell. An unfinished creation then goes on by itself |

On a cell with a local volume and a recorded backup, an unfinished creation whose vault is still on files is withdrawn by
itself, and the cell stays on files.

### Move named cells into the vault store

A named cell moves from Markdown files into the vault store on the image it runs. cellctl moves one cell at a time,
in the order of the list, each in its own upgrade window. No image update starts while a move runs, and no other named
cell starts while one is `moving`, `failed` or `unclear`.

A cell that waits for a newer image moves in the hold of that upgrade. The owner's cell updates first and at once, so its
move then starts outside its window. To keep a move in the window, name the cell after its update.

1. Check that the cell's image holds `VAULT_STORE_CLOUD_V1`. An older image records `CELL_STORE_NOT_RELEASED`, which counts
   as a failed attempt.
2. Check that `cellctl.upgradeWindow.enabled` is `true`. With windows off, a named cell moves only when an image update
   restarts it.
3. Check that `cellctl.sourceErasureCellIds` does not name the cell. Store mode refuses every Source erasure, so the
   chart refuses such a cell.
4. In the private values, set `cellctl.storeBackupChecks` to `true` and add the cell to
   `cellctl.storeMigrationCellIds`. Give its page count and time budget in `cellctl.storeMigrationEstimates`, so that
   the readiness deadline allows for the move. Name one cell for each release: when you name two at once while an image
   update is due, the update runs first and the cell stops a second time for its move.
5. Upgrade the release. The change restarts cellctl and no cell. Change no list of cells while a cell is `moving`: its
   hold finishes what it started, also when the new list no longer permits it.
6. Read each named cell's action, its state and the time of its last change:

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT cell_id, custody_observation::jsonb -> 'store_move' AS store_move FROM exomem_cloud_cells WHERE custody_observation::jsonb ? 'store_move'"
   ```

| State | Meaning | Step |
|---|---|---|
| `listed` | The cell waits for its window, or for a newer image | When it stays so after the window, read the rollout's error: a paused rollout starts nothing |
| `moving` | The cell's hold runs: restore point, move, start | None. `cloud-rollout-held` alerts when it takes too long. When the cell was stopped before its result was read, no hold runs: take it off the list |
| `moved` | The cell serves the wanted mode: the store after a move, files after a rollback | Remove it from the list when you want. The state stays |
| `failed` with `error` `BACKUP_FAILED` | The restore point failed, so the vault was not touched | Find the backup's code in cellctl's log (`backup failed`) and repair the cause. Take the cell off the list and upgrade the release. Read that the state is gone, then name the cell again |
| `failed` without `error` | The attempt ended and the cell serves the mode it had | Follow the steps below. To let the next named cell go on, take this one off the list. Two failed cells block each other: retry them one at a time |
| `unclear` | Readiness gives no mode or no outcome | Read the cell's log. No other named cell starts until it is clear or you take it off the list |

A failed move starts no second attempt. When the cell missed its readiness deadline, the rollout is paused too: follow
"Read and clear a paused rollout". Then find the cause in `vault_store.last_outcome` of the cell's readiness answer and
repair it. To permit one more attempt, map the cell to the reference that cellctl logs (`retry reference`, in the cell's
window) in `cellctl.storeMigrationRetryAfter` and upgrade the release. Remove that entry after the attempt. When
`last_outcome` is `CELL_STORE_MIGRATED` although the cell serves files, a restore undid the move because the cell was not ready in time:
the cause is in the log of the cell's start.

| `last_outcome` or log event | Cause | Step |
|---|---|---|
| `VAULT_STORE_SIDECAR_NOT_READY` | The cell's word index cannot be read, or the move ran inside an update to a release with another word-index version. Nothing was moved and the cell stays on files | None on the cell: it rebuilds the index while it serves. Then permit one more attempt |
| `CASE_COLLISION` | Two folders or two files of the vault have names that differ only in letter case or in Unicode form. The store keeps one of two such names. The cell stays on files | The answer and the log name no path, so the owner of the cell looks for them. `inspect_memory(operation="maintenance.path_variants", arguments={"dry_run": true})` lists the folders, and the owner merges them as `vault-care.md` of the skill says. That list has no pairs of files: the owner renames one file of each pair. A pair in the trash counts too. Then permit one more attempt |
| `VAULT_STORE_VERIFICATION_FAILED` | The copy in the store did not equal what the cell's files give: its word index was behind the files, or the store cannot give back a page byte for byte. No page was moved and the cell stays on files | The owner of the cell runs `maintenance.reconcile`, which brings the index up to the files. Then permit one more attempt. When the same code comes back, take the cell off `cellctl.storeMigrationCellIds` and report a defect in Evermatter: the cell keeps its files until a release repairs it |
| `COLLECTION_STORE_SYNC_PENDING`, or the event `cell_store_import_unfinished` | The Records and Planning are in the store, but their copy or marker is not finished, often for want of disk room | Make room on the volume and restart the cell. Its start finishes the step. Until then the cell serves its pages and refuses its Records and Planning |
| `VAULT_STORE_RELATIONS_MISSING` | A page carries a relations block, and the relationships that it counts are not in the vault's relations files for that page. Usually the page came from a copy or a backup without the `.evermatter-relations.jsonl` files, or it is a copy whose original lies in another folder. Nothing was moved and the cell stays on files | The answer and the log name no page, and `store-mode migrate --dry-run` refuses on a cell. The owner of the cell finds the page: a search with `ask_memory` for `Stored relationships`, the heading of each block, returns the pages that carry one. Look first at a page without its own `.evermatter-relations.jsonl` file. Bring back the `.evermatter-relations.jsonl` files from that copy or backup, each beside its page. When they are gone, or the page is a copy, the owner of the cell removes the block from the page. A copy loses nothing by that, because its original keeps the relationships. The block is the lines from `<!-- evermatter:relations sha256=` to `<!-- evermatter:relations-end -->`. Then permit one more attempt |
| The event `vault_store_compaction_failed` | A rollback took the cell's pages back to files, but the clean-up of the store file did not finish. The cell serves its files and saves. Text of the pages that the store dropped can still be in the store file. The code `LOG_IN_USE` means that another program was reading the store. `WRITER_FENCED` and `COLLECTION_STORE_LEASE_REQUIRED` mean that the start lost its writer lease; a release up to 0.164.1 can then refuse the cell. `SQLITE_NOTADB` and each code that starts with `SQLITE_CORRUPT` have their own row below. Every other code usually means that the disk had no room | Unless the code is one of these three, make room on the cell's volume and in its folder for temporary files. Then restart the cell on this release: it compacts its store at its next start. Each start tries again, and logs the event again, until the clean-up succeeds |
| The event `vault_store_compaction_failed` with the code `SQLITE_NOTADB` or one that starts with `SQLITE_CORRUPT` | The store file is damaged. The cell's pages are in its files, and it serves them. The store can hold the only current Records and Planning rows. More room does not help, and each start logs the event again | Keep the cell on its files and restore nothing: a backup from before the rollback would put older pages over the files. Keep a copy of the store file with its `-wal` and `-shm` files, and write the owner of the store |

The Records and Planning move first. When the move of the pages is then refused, as with
`VAULT_STORE_VERIFICATION_FAILED`, the pages stay in files and the Records and Planning stay in the store. The cell
answers and saves both, and the next attempt moves the pages only.

A cell can be `moved` while its Records and Planning stay in files, because one of them could not be imported. They still
answer and save. `vault_store.collections_in_files` of the cell's readiness answer gives their number.

A cell that serves its pages from files can refuse its Records and Planning. Its readiness answer then carries
`vault_store.collections: refused`, and `vault_store.collections_code` gives the cause: `COLLECTION_STORE_SYNC_PENDING`
is the unfinished step of the table above, and every other code is the store that could not be opened at this start. Both
fields are read when the process starts, and a start that opens the store no longer shows them.

When the rollout is paused with `UPGRADE_READINESS_TIMEOUT` and the cell still has its `upgrade` hold, the cell served
after its move and then lost its pod. cellctl restores nothing, because the restore point is older than the saves made
since. The hold keeps its image, so a new release does not reach the cell, and every other update waits. Take the first
way out that works:

1. Repair the pod's start. The hold then ends by itself.
2. When the image cannot start, give the hold a repaired image. Use the digest of a signed release, because admission
   refuses any other image:

   ```bash
   kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE to exo-cell-ID or evm-cell-ID}" annotate --overwrite statefulset cell "exomem.io/upgrade-target=${REPAIRED_IMAGE:?set REPAIRED_IMAGE to the digest of a signed release}"
   ```

   Read the target and the image until both show the repaired one. When the target reads as before, a pass wrote it back:
   set it again.

   ```bash
   kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE}" get statefulset cell -o json | jq -r '.metadata.annotations["exomem.io/upgrade-target"], .spec.template.spec.containers[0].image'
   ```

   Then delete the broken pod. Kubernetes does not replace a pod that is not Ready:

   ```bash
   kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE}" delete pod cell-0
   ```

3. Go on only when the new pod runs the repaired image and also fails. Then return to the restore point. The cell loses
   every save made since the move. Remove the mark and read that it is gone. When it is back, a pass wrote it again: remove
   it again. The next pass then restores the point:

   ```bash
   kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE}" annotate statefulset cell exomem.io/store-served-
   kubectl --namespace "${CELL_NAMESPACE:?set CELL_NAMESPACE}" get statefulset cell -o json | jq '.metadata.annotations["exomem.io/store-served"]'
   ```

Clear the pause only when the pod is Ready, because each pass with a lost pod pauses the rollout again. After way 2, first
release the repaired image to the cells. Else the cell's next window takes it back to the broken image.

To take the pages of a moved cell back to files, with every change saved since the move, put the cell in
`cellctl.storeMigrationRollbackCellIds`. Its Records and Planning stay in the store and go on from there. The rollback
runs in the same way as a move. Take the cell off `cellctl.storeMigrationCellIds` in the same change. Else the
cell moves into the store again when you remove its rollback entry.

### Read and clear a paused rollout

Load `EVERMATTER_ADMIN_TOKEN` and `EVERMATTER_SUBSTRATE_URL` into the shell for these steps only.

1. Read the rollout view:

   ```bash
   : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && curl --fail-with-body -sS -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release/rollout" | jq .view
   ```

2. Find the held cell and its error in cellctl's log:

   ```bash
   kubectl -n exomem-cloud logs deployment/cellctl --since=24h | grep -E 'cloud-rollout-paused|failed with|rollout pauses'
   ```

3. Fix the cause. For a broken release, fix forward: set the fixed release's image and tag with the admin token.

   ```bash
   : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && jq -n --arg image "$FIXED_IMAGE" --arg release "$FIXED_TAG" '{cellImage: $image, release: $release}' | curl --fail-with-body -sS -X PUT -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") -H 'Content-Type: application/json' --data @- "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release" | jq .success
   ```

4. Clear the pause:

   ```bash
   : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && curl --fail-with-body -sS -X PUT -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") -H 'Content-Type: application/json' --data '{"clearRolloutPause":true}' "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release" | jq .success
   ```

5. Run step 1 again and check that it shows `"paused": false`.
6. Remove the admin token from the shell with `unset EVERMATTER_ADMIN_TOKEN`.

Expected result: step 4 prints `true`, step 5 shows `"paused": false`, and `cloud-rollout-paused` resolves on
cellctl's next pass.

### End a forward-only hold

The error `UPGRADE_FORWARD_ONLY` means that an attempt across a one-way `cell` barrier missed readiness. The target
may have changed state that the previous image cannot read, so cellctl did not restore. The cell stays stopped under
its upgrade hold, with the attempt's restore point kept.

Do one of these:

- Fix forward: set the held cell's own image to the fixed release with the admin token. Then do steps 3 and 4 of
  "Read and clear a paused rollout". Without the cell's own image, cellctl retries the cell's pinned target, not the
  fixed release. A second miss holds the cell again. After the cell is Ready on the fixed release, clear its own
  image with the admin token, so that later releases reach it.
  1. Load `EVERMATTER_ADMIN_TOKEN` and `EVERMATTER_SUBSTRATE_URL` into the shell, as in "Read and clear a paused rollout". Set `CELL_ID` to the held cell, and `FIXED_IMAGE` to the fixed release's image. Choose only a release the canary already runs: a cell's own image bypasses the canary-first rule.
  2. Set the cell's own image. The token goes in through a header file that the shell builds from the variable, so it never appears in curl's argument list:

     ```bash
     : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && jq -n --arg cell "$CELL_ID" --arg image "$FIXED_IMAGE" '{cellId: $cell, cellDesiredImage: $image}' | curl --fail-with-body -sS -X PUT -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") -H 'Content-Type: application/json' --data @- "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release" | jq .success
     ```

  3. Clear the pause (step 4 of "Read and clear a paused rollout"). Wait until the cell is Ready on the fixed release.
  4. Clear the cell's own image. A `null` value returns the cell to the fleet's `cell_image`:

     ```bash
     : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && jq -n --arg cell "$CELL_ID" '{cellId: $cell, cellDesiredImage: null}' | curl --fail-with-body -sS -X PUT -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") -H 'Content-Type: application/json' --data @- "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release" | jq .success
     ```

  Expected result: steps 2 and 4 each print `true`.
- Restore by hand with [cloud-operator-restore.md](cloud-operator-restore.md), from the attempt's own backup
  (`exomem.io/pre-upgrade-snapshot` on the cell's StatefulSet). Then set the cell's own image with the admin token,
  and do step 4.

After either option, remove the admin token from the shell with `unset EVERMATTER_ADMIN_TOKEN`.

### Never withdraw across a one-way barrier

Do not set `cell_image` back to a release before a one-way `cell` barrier that cells already run past. cellctl
refuses that move: it starts no attempt, keeps each cell on its image, and pauses the rollout with
`UPGRADE_BACKWARD_CROSSING`. Fix forward with a new release instead, then clear the pause.

### Never withdraw below a cell's state floor

A cell's vault can record a format that older releases refuse, and no withdrawal clears it:

- A cell created on v0.188.0 or later records shared original storage at its first start. No release before v0.188.0
  starts it, and no cleanup removes the format.
- A cell that cancelled a held upload on v0.184.0 or later records the held-upload cancellation format. No release
  before v0.184.0 starts it.
- A cell whose owner commits a governance scope with `serves_view` records the read-view format. No release before
  the release that ships `read-views-v1` starts it. The owner's policy commit that removes the last `serves_view`
  scope drops the format, so an older release starts the cell again only after that commit.

A withdrawal below a cell's floor fails that cell's attempt: the cell misses readiness, cellctl restores it from its
restore point, and the rollout pauses. Fix forward with a new release instead. The offline cleanup of the
cancellation format in [managed-service-upgrades.md](../managed-service-upgrades.md#a-supervisor-older-than-the-vaults-state)
is for a stopped self-hosted server; this runbook has no Cloud procedure for it.

### Respond to a release or rollout alert

| Alert | Meaning | Step |
|---|---|---|
| `cloud-release-platform-needed` | The release changes the chart or cellctl since the platform's release, or no platform Deployment exists | Upgrade the platform to the release ("Render and upgrade the release"), then "Record the platform Deployment". The next run resolves the alert. The run may have rolled out the newest release that the platform carries instead (log `COVERED_RELEASE <tag>`); the fleet still lacks the newest release until the upgrade |
| `cloud-release-barrier` | A barrier entry at or below the release is not crossed. The workflow log names its ID. The run may have rolled out the newest release below the barrier that the platform carries (log `COVERED_RELEASE <tag>`) | Do the entry's runbook step (`runbook` in `infra/contracts/upgrade-barriers-v1.json`), upgrade the platform, and record the Deployment with the ID in `CROSSED` |
| `cloud-release-behind` | The fleet has run an older release for longer than `CLOUD_DEPLOY_RELEASE_BEHIND_HOURS` (default 48), counted from the oldest release that it lacks. The daily workflow log shows `RELEASE_BEHIND hours=<n>` | Resolve the alert that names the cause: `cloud-release-platform-needed`, `cloud-release-barrier` or `cloud-rollout-paused`. With none active, read the code that the newest `cloud-deploy` run prints. The next run resolves the alert. A run that prints `RELEASE_BEHIND_UNKNOWN` sends no transition: the rollout view had no fleet release, or the release list could not be read |
| `cloud-cell-pinned` | A running or read-only cell has its own image, and it differs from the fleet's `cell_image`. The log shows `CELLS_PINNED <count>` | "Find the cells pinned off the fleet image", then clear each cell's own image. The next run resolves the alert |
| `cloud-deploy-failing` | The newest `cloud-deploy` run ended on a failing code that has no alert of its own, such as `ATTESTATION_UNVERIFIED`, `CELL_IMAGE_NOT_PUBLISHED`, `GITHUB_API_FAILED`, `REGISTRY_LOOKUP_FAILED` or a `SUBSTRATE_` code. The run's log shows the code | Read the code in the newest `cloud-deploy` run's log and fix its cause. The next run resolves the alert |
| `cloud-rollout-paused` | The rollout is paused, for any error code | "Read and clear a paused rollout". For `UPGRADE_FORWARD_ONLY`, "End a forward-only hold" |
| `cloud-rollout-held` | A cell's upgrade or restore hold is older than `alerts.rollout_held_warn_seconds` | Find the cell in cellctl's log (`grep cloud-rollout-held`). Check its pod and its backup or restore Job with `kubectl -n exo-cell-<cell id> get pods,jobs` |
| `cloud-rollout-stalled` | A cell has stayed behind its target for longer than `alerts.rollout_stalled_warn_seconds` | Find the cell in cellctl's log. A busy cell rolls only in the last `cellctl.upgradeWindow.forceMinutes` of its window: raise that value, or set `cellctl.upgradeWindow.enabled: false` for one platform upgrade |
| `cloud-rollout-canary-waiting` | The canary has stayed behind its target for longer than `alerts.canary_wait_warn_seconds` | Check the canary's pod and readiness. A canary that is stopped or refused holds every tenant |
| `cloud-catalogue-build-missed` | A cell upgrades and rebuilds its catalogue while it is stopped, because it had no finished catalogue build | Let the upgrade finish: the alert resolves when it ends. Find the cell and the outcome in cellctl's log (`grep 'no finished catalogue build'`), and act before the next release that needs a new catalogue. `failed`: with memory left on the node, the build most likely reached its own memory limit. `timed-out` or `cut-short`: the build needs more time than the window gives, or started late in it. `unplaced`: compare the node's `Allocated resources` in `kubectl describe node` with `cellctl.catalogueBuildResources.requests`. `slot-held`: another cell of the node built or upgraded in the same window hour. `cancelled`: a pause, a due backup, a target change or a closed window ended the build. `unavailable`: read the lines before it for the Kubernetes error. The alert stays silent for a rebuild with no recorded outcome (the canary, a tenant-locked cell, or a build that a due backup or a changed render digest kept from starting) and for a build that `succeeded` when the cell's start-up did not adopt its copy. `cloud-rollout-held` covers both, but only once the hold is older than 60 minutes (`alerts.rollout_held_warn_seconds`), so a shorter rebuild raises nothing |

### Respond to a protected-executor alert

These alerts exist only on a cluster with the Prometheus operator's `monitoring.coreos.com/v1/PrometheusRule` API and a scrape namespace set in `protectedExecutor.metricsScrapeNamespace`.

| Alert | Meaning | Step |
|---|---|---|
| `ExomemExecutorRouteErrors` | More than `alerts.executor_route_error_ratio` of the executor's restore, registration or export answers over `alerts.executor_alert_window_seconds` were `unavailable` or `failed` | Read the executor log (`kubectl -n exomem-protected-executor logs deployment/exomem-protected-executor`). Check the control database, the Kubernetes API and Substrate first; for export-only errors check the staging Secret and bucket as "Enable the protected executor" says. Correct the dependency, then roll the executor |
| `ExomemExecutorRouteLatency` | The executor's p95 route latency over `alerts.executor_alert_window_seconds` is above `alerts.executor_route_latency_p95_seconds` | Check the same dependencies and the executor's CPU use. A relay under export load is capacity, not an attack: raise `protectedExecutor.resources` or reduce concurrent exports after measuring the relay |
| `ExomemExecutorMetricsAbsent` | For `alerts.executor_alert_window_seconds`, Prometheus has held no `evermatter_executor_*` series, so the two alerts above cannot fire | Check that the executor Deployment runs and that `protectedExecutor.metricsScrapeNamespace` names the scraping Prometheus. Then check that the executor image is from v0.235.0 or later: an older image exports the old `exomem_executor_*` names. Roll the executor to the release's own image |

### Find the cells pinned off the fleet image

The rollout view counts these cells but does not name them.

Load `EVERMATTER_ADMIN_TOKEN`, `EVERMATTER_SUBSTRATE_URL` and `EVERMATTER_CELLCTL_DSN` into the shell for these steps only.

1. Read the fleet's image from the rollout view:

   ```bash
   : "${EVERMATTER_ADMIN_TOKEN:?set EVERMATTER_ADMIN_TOKEN}" "${EVERMATTER_SUBSTRATE_URL:?set EVERMATTER_SUBSTRATE_URL}" && FLEET_IMAGE=$(curl --fail-with-body -sS -H @<(printf 'Authorization: Bearer %s\n' "$EVERMATTER_ADMIN_TOKEN") "$EVERMATTER_SUBSTRATE_URL/api/evermatter/admin/cloud-release/rollout" | jq -er '.view.cell_image // empty') && : "${FLEET_IMAGE:?the rollout view returned no fleet image}"
   ```

2. List each running or read-only cell whose own image is another:

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT cell_id, desired_image FROM exomem_cloud_cells WHERE desired_state IN ('running','read_only') AND desired_image IS NOT NULL AND desired_image <> '${FLEET_IMAGE:?set FLEET_IMAGE with step 1}' ORDER BY cell_id"
   ```

3. For each cell, set `CELL_ID` and clear its own image with step 4 of "End a forward-only hold". A cell whose own image stays set keeps the alert active.

4. Remove the admin token and the image from the shell with `unset EVERMATTER_ADMIN_TOKEN FLEET_IMAGE`, so a later pass cannot reuse a stale image.

Expected result: step 2 lists no rows, and `cloud-cell-pinned` resolves on the next `cloud-deploy` run.

### Rotate a key under upgrade windows

A rotation that changes the render digest, such as a new cell-token key version, restarts each cell in its own
upgrade window. A step that retires the previous key version must wait until every cell runs the new render.

1. Note the time when the rotation's platform upgrade finished, in UTC.
2. List each cell pod's start time:

   ```bash
   kubectl get pods -A -l app.kubernetes.io/name=exomem-cell -o custom-columns=NAMESPACE:.metadata.namespace,STARTED:.status.startTime
   ```

3. Retire the previous version only when every cell pod started after the time from step 1.

For an urgent re-render, set `cellctl.upgradeWindow.enabled: false` for the rotation's platform upgrade. cellctl then
re-applies cells one at a time as soon as each is eligible. Set it back to `true` after the retire step.

### Clear an `IDENTITY_CONFLICT`

`IDENTITY_CONFLICT` means that cellctl found a namespace or volume that the cell's row does not account for.
cellctl stops the cell: the row reads `observed_state = failed` and `ready = false`.
cellctl does nothing more for that cell until its `generation` is higher than its `observed_generation`.
These are the causes:

- Both `exo-cell-<cell id>` and `evm-cell-<cell id>` exist.
- The cell's namespace exists without the label `exomem.io/cloud-cell=<cell id>`, or with another cell's ID.
- The cell's claim binds a volume that the row, the claim or the storage class does not match.

1. Set `CELL_ID`, then read the row:

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT cell_id, observed_state, last_error_code, volume_id, generation, observed_generation FROM exomem_cloud_cells WHERE cell_id = '$CELL_ID'"
   ```

   Expect `last_error_code` to read `IDENTITY_CONFLICT`.
2. Read the cell's namespaces and their labels, under both names:

   ```bash
   kubectl get namespace "exo-cell-$CELL_ID" "evm-cell-$CELL_ID" --ignore-not-found --show-labels
   ```

3. If both namespaces exist, list the claims and pods in each: `kubectl -n "<name>" get persistentvolumeclaim,pods`.
4. If `exo-cell-$CELL_ID` holds the cell's `cell-data` claim, delete `evm-cell-$CELL_ID`. Delete it only when it holds no claim and no pod.
5. If `evm-cell-$CELL_ID` holds the claim, stop and escalate. No procedure moves a cell between names.
6. If a namespace has no label for the cell, or a volume does not match, stop. Find the cell's data first, as "Row error codes" in [Cloud node loss](cloud-node-loss.md#row-error-codes) says. Never relabel to clear the code.
7. After you remove the cause, raise the row's generation so that cellctl looks at the cell again. Only the control database's owner can do this, and it is a production write: run it only with that authority.

   ```sql
   UPDATE exomem_cloud_cells SET generation = generation + 1 WHERE cell_id = '<cell id>';
   ```

   The `UPDATE` must report `UPDATE 1`.

Expected result: within a few minutes the row's `last_error_code` is empty and its `observed_state` leaves `failed`.

## After the backup key conversion

Do this section once, after the upgrade's verify step (the command runs it, or "Manual fallback › Verify").
When a follow-up release is planned, such as the second release of a key custody cutover, do it after that
release instead.

The temporary copy must not outlive the upgrade. cellctl erases a deleted cell's wrapped keys on its first pass.
A copy would keep the key of a cell after its deletion, and defeat the key expiry that the platform promises.

A cell with local storage backs up each hour. Another cell backs up once a day, in the window that
`cells.backupWindow` sets. Its default is 02:00 to 05:00 UTC.

1. Note the time when the last cell pod is Ready, as `date -u +%FT%TZ` prints it. Call it the rollout end.
2. Note the time of the temporary copy from "Before the upgrade", in UTC. Call it the copy time.
3. Put the copy time in this query. Run it until each `last_backup_at` is after the rollout end.

   ```bash
   psql "${EVERMATTER_CELLCTL_DSN:?set EVERMATTER_CELLCTL_DSN}" --command "SELECT cell_id, last_backup_at FROM exomem_cloud_cells WHERE cell_root_key_wrapped IS NOT NULL AND created_at < '<copy time>+00' AND desired_state IN ('running','read_only') ORDER BY cell_id"
   ```

   The query leaves out a cell created after the copy, because the copy does not hold it.
4. After 26 hours, read the cellctl log since the rollout end for each cell that still has no such backup.

   ```bash
   kubectl --namespace exomem-cloud logs deployment/cellctl --since-time=<rollout end> | grep -F '<cell id>'
   ```

5. If the cellctl pod restarted since the rollout end, run the command of step 4 again with `--previous`.

   A cell with nightly backups logs a failure only inside its backup window. Finding no line is not a cause.

   cellctl unwraps the backup key before it makes the backup Job. A failed unwrap makes no Job, only this log line.
6. If a `reconcile failed for cell` line names `unwrap_secret` or `_resolve_secret_material`, keep the copy. Stop here.
7. After a stop at step 6, fix forward as "If the upgrade fails" step 8 says. Then repeat this section.
8. For any other cause that you found, fix it so that the cell can back up.
9. After three windows with no backup and no log line, find why cellctl skips the cell, such as a park.
10. Keep the copy while a listed cell has no backup after the rollout end. Repeat step 3 after its next window.
11. When each listed cell has a backup after the rollout end, delete the temporary copy of the key columns.

    ```bash
    rm "${EVERMATTER_UPGRADE_DIR:?set EVERMATTER_UPGRADE_DIR}/cell-keys-before.csv"
    ```

Expected result: `cell-keys-before.csv` is gone, and each listed cell has a backup that is newer than the rollout end.
A cell that is deleted meanwhile leaves the query, so it does not hold the copy.
