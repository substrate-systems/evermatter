<!-- authority:non-specification -->

# Dedicated K3s agents (servers Terraform does not create)

Add, unlock, repair or remove an Evermatter Cloud K3s agent on a machine Terraform
does not create: a Hetzner dedicated or auction server, or a server at another
provider (openspec `move-cloud-cells-to-local-storage` D2 and D8). You install
the OS. Ansible does the rest:

- a private link to the cluster: a vSwitch VLAN on Hetzner, WireGuard elsewhere;
- md RAID1 over two data disks or partitions, with LUKS2 on top;
- Clevis bound to Tang on the K3s server, plus an escrowed recovery passphrase;
- the `cells` volume group and its thin pool for TopoLVM;
- a K3s agent that starts only after the storage is unlocked.

Terraform-created agents keep [cloud-node-pool.md](cloud-node-pool.md).

## Preconditions

- The server is bought and reachable in its provider's rescue system or
  installer. Nothing here buys hardware or calls a provider API.
- Evermatter Cloud runs TopoLVM with the `thin` device class, or you accept that
  the agent publishes 0 cell slots until it does. The join says which.
- The Tang key set is escrowed, once, before the first dedicated agent. Generate
  it with `jose` and hand it straight to SOPS. It is never written to disk or
  shown:

  ```bash
  repo_root="$(git rev-parse --show-toplevel)"
  matrix="$repo_root/infra/contracts/secret-destinations-v1.json"
  { jose jwk gen -i '{"alg":"ES512"}'; jose jwk gen -i '{"alg":"ECMR"}'; } | jq -cs '{keys: .}' \
    | infra/scripts/secret_handoff.py --matrix "$matrix" --repository-root "$repo_root" \
        --secret dedicated_host_tang_keys --version v1 \
        --destination ansible.hosted-node.tang-keys.active \
        --destination escrow.tang-keys.active --source stdin
  ```

  Escrowing activates nothing. Activate the key set in a reviewed commit that
  adds `"ansible.hosted-node.tang-keys.active": "v1"` to the `destinations` of
  `infra/contracts/active-ansible-selection-v1.json`.

- Each host has its own recovery passphrase, so each host has its own entry in
  `infra/contracts/secret-destinations-v1.json`. Add it in the change that adds
  the host, using the host name with every `-` written as `_` in the variable:

  ```json
  "dedicated_host_recovery_passphrase_exomem_agent_dx1": {
    "sources": [{"kind": "stdin"}],
    "destinations": {
      "ansible.hosted-node.recovery-passphrase-exomem-agent-dx1.active": {
        "kind": "sops_ansible_vars", "slot": "active",
        "target": "infra/secrets/ansible/recovery-passphrase-exomem-agent-dx1.{version}.sops.json",
        "variable": "dedicated_host_recovery_passphrase_exomem_agent_dx1"
      },
      "escrow.recovery-passphrase-exomem-agent-dx1.active": {
        "kind": "sops_escrow", "slot": "active",
        "target": "infra/secrets/escrow/recovery-passphrase-exomem-agent-dx1.{version}.sops.json",
        "secret_key": "passphrase"
      }
    }
  }
  ```

  Then generate and escrow it:

  ```bash
  openssl rand -base64 48 | tr -d '\n' | infra/scripts/secret_handoff.py \
    --matrix "$matrix" --repository-root "$repo_root" \
    --secret dedicated_host_recovery_passphrase_exomem_agent_dx1 --version v1 \
    --destination ansible.hosted-node.recovery-passphrase-exomem-agent-dx1.active \
    --destination escrow.recovery-passphrase-exomem-agent-dx1.active --source stdin
  ```

  In the same change, activate it: add
  `"ansible.hosted-node.recovery-passphrase-exomem-agent-dx1.active": "v1"` to
  `infra/contracts/active-ansible-selection-v1.json`.

## Install the OS

The host runs Ubuntu 24.04 with no swap, and two unformatted data disks or
partitions of equal size.

On Hetzner, boot the rescue system and copy
`infra/ansible/installimage/dedicated-host-autosetup.conf` to `/autosetup`. Fill in
the disks and host name, then run `installimage`. It puts the OS on a small
RAID1 and leaves the rest of both disks unallocated. Still in the rescue
system, add one unformatted partition per disk in the free space:

```bash
sgdisk --new=0:0:0 --typecode=0:fd00 --change-name=0:exomem-cells /dev/nvme0n1
sgdisk --new=0:0:0 --typecode=0:fd00 --change-name=0:exomem-cells /dev/nvme1n1
ls -l /dev/disk/by-id/ | grep -- '-part4'
```

On a server with separate data disks, list only the OS disks in the autosetup
and skip `sgdisk`. At another provider, use its installer the same way: OS on
its own disks or partitions, and two data disks or partitions left
unformatted.

Name data disks by `/dev/disk/by-id/`, because kernel names can change between
boots. The role refuses a data disk that holds a filesystem, a partition table
or another array. It refuses one that something holds or mounts in every case.
If a disk carries old signatures you mean to destroy, list it under `wipe` for
the bootstrap run, then remove that entry.

Enroll the host in NetBird with substrate-infra's `ansible/administration.yml`,
as [cloud-node-pool.md](cloud-node-pool.md#add-a-node) describes. `site.yml` refuses a host
it cannot administer over NetBird.

## Choose the private link

Precondition for either link: every node runs flannel at a `k3s_flannel_mtu`
of 1400, so VXLAN packets are 1400 bytes. A vSwitch carries at most 1400, and
the role's WireGuard interface 1420. Until the MTU is set, flannel takes the
Cloud interface's 1450, and a dedicated agent never receives those packets. The
role refuses a vSwitch or WireGuard host until the MTU is set, so roll it out
first, as in [Roll out the flannel MTU](#roll-out-the-flannel-mtu).

- **Hetzner dedicated: vSwitch.** Create the vSwitch in Robot, attach the
  server, and set the foundation variable. Plan and apply as usual. This adds
  one subnet and changes nothing else:

  ```bash
  # terraform.tfvars (foundation)
  #   vswitch = { id = 54321, vlan_id = 4000, subnet_cidr = "10.50.2.0/24" }
  infra/scripts/plan.sh foundation /run/user/$UID/foundation-vswitch.tfplan
  infra/scripts/apply_saved_plan.sh foundation /run/user/$UID/foundation-vswitch.tfplan
  ```

  Give the host an address in that subnet. It must not be the gateway, which
  is the subnet's first address.
- **Other provider: WireGuard.** Pick a private address outside the Hetzner
  network, for example from `10.51.0.0/24`. Every K3s node peers with the host
  over UDP 51820, and the inter-node firewall admits it on `wgexomem`.

## Roll out the flannel MTU

Run this once per cluster, before the first dedicated join, in an operator
window. The rollout is a reviewed commit that sets `k3s_flannel_mtu: 1400` in
`infra/ansible/roles/k3s/defaults/main.yml`. 1400 is `k3s_vswitch_mtu`, the
smallest dedicated link. Before that commit, the k3s role leaves
`k3s_flannel_mtu` unset and installs no flannel configuration.

A node's first `site.yml` run with the value installs the flannel
configuration. It adds `flannel-conf` to the node's K3s configuration, and
`cluster-cidr` on the server. It then recreates `flannel.1`: it stops K3s,
deletes the device and starts K3s. A plain restart would keep the old MTU. Cell
pods keep running while K3s is stopped. The run fails unless `flannel.1` and
`FLANNEL_MTU` in `/run/flannel/subnet.env` both read 1350, which is 1400 less
VXLAN's 50 bytes.

1. Check that every node's pod range is inside the role's `k3s_cluster_cidr`, `10.42.0.0/16`: `kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name} {.spec.podCIDR}{"\n"}{end}'`. If a range is outside it, stop: the role's value does not match the cluster.
2. Converge the fleet with the gate of [Converge the fleet](cloud-platform-deploy.md#converge-the-fleet) at current `main`, and wait for it to pass. The window's run then changes only the MTU. From then on, start no platform deploy or cell image release until the last step is done.
3. Merge the reviewed commit only now: after the merge, every `site.yml` run, the deploy gate included, rolls the MTU out on each node it reaches.
4. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), converge the server, with the inventory and variables of [Add the host](#add-the-host): `infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml "${fleet_vars[@]}" -- --limit exomem-alpha`.
5. If the cluster has agents, converge one canary agent, then each other agent, one at a time. End the same command with `-- --limit 'exomem-alpha,<agent>'`: an agent's run needs the server's facts from the same run, and the server reports no change.
6. On each node, read the MTU: `ssh exomem-admin@<node> 'cat /sys/class/net/flannel.1/mtu; grep FLANNEL_MTU /run/flannel/subnet.env'`.
7. Only if the cluster has agents, and outside the 02:00–05:00 UTC backup window, restart the platform workloads that run on the pod network, so that they take the new MTU. Workloads on the host network keep the host's MTU and are skipped:

   ```bash
   for namespace in kube-system exomem-platform exomem-cloud exomem-edge; do
     kubectl get deployments,daemonsets,statefulsets --namespace "$namespace" -o json \
       | jq -r '.items[] | select(.spec.template.spec.hostNetwork != true) | "\(.kind | ascii_downcase)/\(.metadata.name)"' \
       | xargs -r kubectl rollout restart --namespace "$namespace"
   done
   ```

Expected result: each run reports "Require the flannel device and new pods at
the configured MTU" as passed, and step 6 prints `1350` and `FLANNEL_MTU=1350`
on every node. A pod that started before its node's run keeps the old MTU until it
restarts, which matters only for traffic to a pod on another node. With the
server as the only node, which is production until an agent token is
selected, no pod traffic crosses nodes, so skip step 7.

Cells take the new MTU when cellctl next recreates their pods, for example at
the next cell image release. Do not delete a cell's pod by hand: that bypasses
cellctl's holds and its backup window.

If a run fails at that check, run the same command again. Every run reads each
node's `flannel.1`, and recreates it while it runs at another MTU.

To undo while no dedicated node is joined, set `k3s_flannel_mtu: 1450`, the
Cloud network's MTU, in a reviewed commit, and repeat steps 4 to 7. Flannel
then sends 1450-byte packets again, as it did with the value unset. The role
refuses 1450 once a vSwitch or WireGuard host is in the inventory, and it
always refuses an unset value.

## Switch the flannel backend

Run this once per cluster, in an operator window, after
[Roll out the flannel MTU](#roll-out-the-flannel-mtu). It moves pod traffic
between nodes from VXLAN, which carries it in clear, to flannel's
`wireguard-native` backend, which encrypts it. Switch while the server is the
only node, before the first agent joins. Then only the server restarts, and no
pod traffic crosses a wire during the switch. A later agent joins with the
backend already in force.

The switch is a reviewed commit that sets `k3s_flannel_backend:
wireguard-native` in `infra/ansible/roles/k3s/defaults/main.yml`. The same
window sets the certificate cap, `k3s_cluster_signing_duration: 1h`, in the
inventory's `infra/ansible/group_vars/hosted_nodes.yml`. The cap limits every
certificate that the CSR API signs to one hour. The role's default stays empty,
because the first run that renders the cap restarts the server. Setting it in
this window makes the switch and the cap share one restart.

A node's run with the commit refuses a node whose kernel cannot load the
`wireguard` module, before it changes anything there. It admits UDP 51830 from
each other node, deletes the rules for VXLAN's UDP 8472 and installs
`wireguard-tools`. It writes the flannel configuration with `Type: wireguard`,
and `flannel-backend` on the server. It then recreates the flannel device: it
stops K3s, deletes `flannel.1` and `flannel-wg`, and starts K3s. Cell pods keep
running while K3s is stopped. The run fails unless `flannel-wg` and
`FLANNEL_MTU` both read 1320, which is 1400 less WireGuard's 80 bytes, and no
`flannel.1` is left.

A step marked *Rehearsed* runs on the pinned K3s version in the `Cloud k3s-link
rehearsal` workflow. The number is the check in
[the rehearsal's README](../../infra/cloud-rehearsal/README.md#private-link-rehearsal-k3s-link).
The rehearsal runs the steps of the role's handler, not Ansible, and has no
firewall and no cells. The role's contract tests cover the run and the firewall
rules.

Prepare the checkout and inventory with steps 1 to 3 of
[Select the merged commit](#select-the-merged-commit). Set `inventory_server`
to the server's inventory name. Open an admin session on that server.
Use its local K3s client and kubeconfig for the checks in this window.
[Cloud operator access](cloud-operator-access.md) describes the session.
Record the cells expected to serve during the switch.

Before the window, prepare three things:

- Converge the fleet with the gate of [Converge the fleet](cloud-platform-deploy.md#converge-the-fleet) at current `main`, and record that commit as `gate_commit`. The switch run then changes only the backend and the certificate cap.
- On the server, check that its kernel loads the WireGuard module: `ssh exomem-admin@<server> 'sudo modprobe wireguard && echo module-loads'`. If it does not print `module-loads`, install the module for the running kernel before the window.
- Open the rollback PR of [Roll the backend back](#roll-the-backend-back) as a draft, stacked on the switch branch, and get its review and green CI. Merge it only if the switch fails.

1. Freeze deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments). Start no platform deploy, cell image release, host join or other playbook until the last step is done.
2. On the inventory server, run `sudo k3s kubectl get nodes -o name`. Thaw and stop unless it returns exactly the server's Kubernetes node name.
3. On the server, check that flannel runs at the MTU rollout's 1350: `ssh exomem-admin@<server> 'cat /sys/class/net/flannel.1/mtu'`. If it does not, thaw deployments and finish the MTU rollout first. Then run `git fetch origin && git diff --quiet "${gate_commit:?}" origin/main -- infra/ansible infra/contracts infra/scripts infra/helm/platform/files/seccomp && echo unchanged`. Continue only if it prints `unchanged`. Otherwise thaw deployments and run the gate first.
4. Merge the reviewed commit only now, then run steps 4 and 5 of [Select the merged commit](#select-the-merged-commit). The inventory must still name that server.
5. Move the prepared rollback PR onto `main` with [Move the rollback PR onto main](#move-the-rollback-pr-onto-main). Its CI then runs during the checks below.
6. Add `k3s_cluster_signing_duration: 1h` to the maintained `infra/ansible/group_vars/hosted_nodes.yml` in the checkout that you run the gate from. Copy it into the selected checkout as step 1 of [Select the merged commit](#select-the-merged-commit) does. The convergence then applies the certificate cap with the same restart, and every later run keeps it.
7. In the selected checkout, run step 5 of [Select the merged commit](#select-the-merged-commit) again. If it prints anything other than the merge commit and `on-main`, run its step 4 again, then this step.
8. Converge the inventory server with the backend change flag, without which the role refuses to change the backend that the server runs: `infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml "${fleet_vars[@]}" --k3s-flannel-backend-change -- --limit "${inventory_server:?}"`. *Rehearsed: k3s-link check 13.*
9. On the inventory server, read the flannel backend: `sudo k3s kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name} {.metadata.annotations.flannel\.alpha\.coreos\.com/backend-type}{"\n"}{end}'`. *Rehearsed: k3s-link check 13.*
10. On the server, read flannel's WireGuard device: `ssh exomem-admin@<server> 'sudo wg show flannel-wg listen-port; cat /sys/class/net/flannel-wg/mtu; grep FLANNEL_MTU /run/flannel/subnet.env; ls /sys/class/net; sudo grep -c cluster-signing-duration=1h /etc/rancher/k3s/config.yaml'`. *Rehearsed: k3s-link check 13, except the certificate cap.*
11. On the server, list the firewall rules: `ssh exomem-admin@<server> 'sudo ufw show added'`.
12. On the inventory server, list cell pods: `sudo k3s kubectl get pods --all-namespaces --selector app.kubernetes.io/name=exomem-cell`. For a missing or unready expected cell, follow [Cell unavailable](#cell-unavailable). Then ask one live cell for an older note through a connected app, and record that recall answers.
13. In the checkout that you run the gate from, move to `main` and confirm that it carries the switch: `git fetch origin && git checkout --detach origin/main && grep -x 'k3s_flannel_backend: wireguard-native' infra/ansible/roles/k3s/defaults/main.yml`. The next routine gate run then cannot undo the switch.
14. Check that the prepared rollback PR is still a draft, so that nobody merges it by mistake: `gh pr view <rollback PR> --json isDraft --jq .isDraft`. If it prints `false`, run `gh pr ready <rollback PR> --undo`.
15. Thaw deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments).

Expected result: the run reports "Require the flannel device and new pods at
the configured MTU" as passed; a rerun after a recovery may skip it, and steps 9
and 10 then decide. Step 7 prints the merge commit and `on-main`. Step 9 prints
`wireguard`. Step 10 prints
`51830`, `1320` and `FLANNEL_MTU=1320`, no `flannel.1` in the device list, and `1` for the certificate cap.
Step 11 succeeds, prints `Added user rules`, and shows no `Exomem K3s inter-node` rule on 8472. Step 12 shows every cell pod running and ready.
Step 13 prints `k3s_flannel_backend: wireguard-native`. After step 14, the
rollback PR shows as a draft.

The rehearsal also shows what the live checks cannot. A capture on the link
during a cross-node HTTP request holds flannel's WireGuard UDP and no HTTP in
clear (check 15). The check permits host-network traffic between the nodes
(the API server's 6443 and the kubelet's 10250); the capture does not show
that such traffic occurs. Inside a WireGuard
private link, a pod packet at the pod MTU crosses unfragmented (check 16).

The switch restarts no workload. A pod that started before the switch keeps
the VXLAN pod MTU until it next starts; cellctl recreates cell pods on its own
schedule, and nobody deletes a cell's pod by hand. While the server is the only
node, no pod traffic crosses a node, so the old MTU carries nothing over the
tunnel. A pod on a later agent starts at the new MTU, and TCP between it and
an older server pod sends segments no larger than the smaller of the two ends'
MTUs, so those connections keep working. The rehearsal keeps one pod at the
VXLAN pod MTU and starts one at the WireGuard pod MTU, and a no-fragment ping
and a 256 KiB TCP body cross between them both ways (check 14).

If a run stops at any task other than the device check, read that task. A
refusal from a guard or the module check changed nothing on the server. A later
failure, such as a package error, K3s not starting or the API not answering,
can leave the firewall on the new port, K3s stopped or the rest of the
convergence undone. Cell pods keep running, and with one server no pod traffic
crosses a node. Keep deployments frozen.

1. Fix the cause that the failing task names. If K3s does not start, read `sudo journalctl -u k3s` on the server.
2. Run steps 7 and 8 again.
3. When the run passes, repeat steps 9 to 12, then run steps 13 to 15.
4. If the window cannot fix the cause, roll the backend back in this window. Keep this freeze and its record. If K3s is stopped, the checks of steps 11 to 14 of [Freeze and thaw deployments](#freeze-and-thaw-deployments) cannot read the cluster: skip them, because this freeze already found no upgrade or restore, and cell upgrades stay paused.

Expected result: the run passes and deployments thaw, or the rollback starts with deployments still frozen.

If a run fails at the device check, it stopped before the rest of the
convergence. A rerun recreates a device whose MTU or backend differs from the
configuration, but not a device that is missing.

1. If that node has neither `flannel-wg` nor `flannel.1` (`ssh exomem-admin@<node> 'ls /sys/class/net'`), restart K3s on it, which creates the device from the configuration on disk: `ssh exomem-admin@<node> 'sudo systemctl restart k3s'`, or `k3s-agent` on an agent.
2. Run steps 7 and 8 again.
3. Repeat steps 9 to 12. The rerun may skip the device check, so steps 9 and 10 decide: a missing device fails the recovery even when the rerun succeeds.
4. When steps 9 to 12 pass, run steps 13 to 15. Until then, keep deployments frozen.
5. If the device check fails again, or step 9 or 10 fails, roll the backend back in this window. Keep this freeze and its record: in place of the rollback's step 1, run only steps 11 to 14 of [Freeze and thaw deployments](#freeze-and-thaw-deployments).

Expected result: steps 9 to 12 pass and deployments thaw, or the rollback starts with deployments still frozen.

### Check an agent's join after the switch

After the switch, a new agent joins with `wireguard-native` from its first
start, so it never sends pod traffic over VXLAN. The rehearsal switches an
agent that has already joined; it does not rehearse a fresh join. Run these
checks after [Add the host](#add-the-host) or
[Add a node](cloud-node-pool.md#add-a-node) joins the first agent, and after
each later join.

1. On the inventory server, read the new node's backend with the command of step 9 of [Switch the flannel backend](#switch-the-flannel-backend).
2. Probe pod traffic from the server to the new node. The probe needs no cell, so it works on an agent that runs none yet.
   1. In the server admin session, start a probe pod on the new node, with the pause image of the pinned K3s. Kubectl may print a Pod Security warning, which does not stop the pod:
      `sudo k3s kubectl run flannel-join-probe --namespace default --image rancher/mirrored-pause:3.6 --image-pull-policy IfNotPresent --restart Never --overrides '{"apiVersion": "v1", "spec": {"nodeName": "<node>", "tolerations": [{"operator": "Exists"}]}}'`.
   2. Wait for the pod and read its IP: `sudo k3s kubectl wait --namespace default --for condition=Ready pod/flannel-join-probe --timeout 120s && probe_ip="$(sudo k3s kubectl get pod --namespace default flannel-join-probe -o jsonpath='{.status.podIP}')" && echo "${probe_ip}"`.
   3. In the same session, ping the pod at the WireGuard pod MTU with fragmentation forbidden: `ping -c 3 -M do -s 1292 "${probe_ip:?}"`. The 1292-byte payload and 28 bytes of headers make 1320 bytes.
   4. Delete the probe pod, also when an earlier sub-step failed: `sudo k3s kubectl delete pod --namespace default flannel-join-probe`.
3. On the server, read the WireGuard peers and the server's clock: `ssh exomem-admin@<server> 'sudo wg show flannel-wg endpoints; date +%s; sudo wg show flannel-wg latest-handshakes'`.
4. For the first agent, capture a gateway request to a cell on it, which is the evidence of `encrypt-cloud-pod-traffic` task 2.2. All three captures print packet headers only and store nothing. If a server has no `tcpdump`, install it first.
   1. On the new node, show packets that must not cross the private link: `ssh exomem-admin@<node> 'sudo timeout 60 tcpdump -nn -q -i <private interface> "ip and (host <cell pod IP> or (host <server private address> and host <node private address> and not udp port 51830 and not tcp port 6443 and not tcp port 10250 and not tcp port 7500))"'`. The filter leaves out flannel's WireGuard, K3s host traffic and Tang.
   2. At the same time, in a second terminal, show flannel's WireGuard on the same interface: `ssh exomem-admin@<node> 'sudo timeout 60 tcpdump -nn -q -i <private interface> "udp port 51830 and host <server private address> and host <node private address>"'`.
   3. At the same time, in a third terminal, show the request inside the tunnel: `ssh exomem-admin@<node> 'sudo timeout 60 tcpdump -nn -q -i flannel-wg "host <gateway pod IP> and host <cell pod IP>"'`.
   4. While all three run, send a request through the gateway to the cell.

Expected result: step 1 prints `wireguard` for the new node. In step 2, the
pod's IP prints, and the ping reports `3 received` and `0% packet loss`. Step 3
lists the new node's private address on port 51830, with a handshake at most
180 seconds before the printed clock. In step 4, the first capture prints no
packet, and the second and third print packets. An empty second capture means
that the interface is wrong, so the first one proves nothing. These commands
are not rehearsed.

If a check fails, first read the server's own backend with the command of
step 9 of [Switch the flannel backend](#switch-the-flannel-backend). If the
server prints `vxlan`, a run that passed the window flag, or a checkout that
carries no guard, reverted it. Converge the whole fleet again, with the agent
in place:

1. Freeze deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments). Run its steps 11 to 14, as before a rollback, in place of its step 10: a held cell must not keep pod traffic in clear.
2. Record when that run changed the server to VXLAN. Print when the server's two files were last written: `ssh exomem-admin@<server> 'sudo stat -c "%y %n" /etc/rancher/k3s/flannel-net-conf.json /etc/rancher/k3s/config.yaml'`. If one run wrote both, their times are close and give the start. If they differ, the exact start is unknown: record both and use the earlier, so the period is an upper bound.
3. In the checkout that you run the gate from, move to current `main` with the command of step 13 of [Switch the flannel backend](#switch-the-flannel-backend).
4. There, run [Check the checkout](cloud-platform-deploy.md#check-the-checkout).
5. There, generate the inventory and select the variables as step 3 of [Select the merged commit](#select-the-merged-commit) does.
6. Converge every node with the backend change flag, without which the role refuses the run: `infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml "${fleet_vars[@]}" --k3s-flannel-backend-change`. Pod traffic between the server and an agent stops until that agent's run ends. *Rehearsed: k3s-link check 13.*
7. Repeat step 9 of [Switch the flannel backend](#switch-the-flannel-backend).
8. When the server prints `wireguard`, record the server's time: `ssh exomem-admin@<server> date`. The VXLAN period runs from step 2's time to this one.
9. Repeat steps 10 to 12 of [Switch the flannel backend](#switch-the-flannel-backend), then the checks of this section.
10. When they pass, thaw deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments).
11. If an agent was joined during the VXLAN period, treat pod traffic as having crossed nodes in clear. If `docs/cloud-security-model.md` or the [privacy page](https://evermatter.ai/privacy) says otherwise for that period, correct each in a reviewed change. The privacy page lives in a separate repository. Name the period and VXLAN as the backend. Do this also when a check fails or you roll back.

Expected result: every node prints `wireguard`, the VXLAN period is on record,
and the checks of this section pass.

If step 6 returns the server to `wireguard` and then stops at an agent, fix the
cause that the run names, then run step 6 again for the whole fleet. If it keeps
failing there, read every node's backend with step 9 of
[Switch the flannel backend](#switch-the-flannel-backend):

- If every other node prints `wireguard`, remove that agent. `remove-agent.yml`
  checks the backend only of the nodes that stay.
- If another agent still prints `vxlan`, the removal refuses. Roll the backend
  back, which converges the server first and so reconnects those agents. If the
  rollback run stops at the same agent, remove that agent then.

If the run cannot return the server to `wireguard`, roll the backend back.

If the server prints `wireguard` and a check still fails, at the first read or
after this recovery, list every node's firewall rules with the command of step
11 of [Switch the flannel backend](#switch-the-flannel-backend). A run from a
checkout that carries no guard can rewrite them and stop before it changes the
backend. If a node lacks a rule on 51830 for another node,
[converge the fleet](cloud-platform-deploy.md#converge-the-fleet) from current
`main` and repeat the checks.

If the rules are right and a check still fails, take the new agent out: cordon it and follow
[Remove the host](#remove-the-host) or
[Remove a node](cloud-node-pool.md#remove-a-node). The server keeps WireGuard.
After this recovery, keep its freeze until the agent is gone, then thaw. Roll
the backend back only if traffic between nodes still fails after the agent is
gone.

If you roll back after this recovery, keep this freeze and its record, and skip
the rollback's step 1. The VXLAN period
then starts at step 2's time, not at the rollback.

### Select the merged commit

Ansible reads the playbook and the role from the checkout you run the wrapper
from, uncommitted edits included. Run the switch and the rollback from a clean
checkout of the PR's merge commit. Prepare it before the merge, so that a
failure stops the window before anything changes.

1. In that checkout, run `git status --porcelain`. If it prints anything, use a fresh clone. Then copy in the maintained group variables, which git ignores and does not list: `install -m 0600 <gate checkout>/infra/ansible/group_vars/hosted_nodes.yml infra/ansible/group_vars/hosted_nodes.yml`.
2. Initialise the Terraform backend, as [Verify](cloud-terraform-backend.md#verify) does: `terraform -chdir=infra/terraform/foundation init -input=false`.
3. Generate the inventory and select the variables with the commands of [Add the host](#add-the-host), from `terraform` to `mapfile`. Do not run its converge line here. Expected result: `infra/ansible/inventory.yml` lists every node, and `fleet_vars` is set.
4. After the merge, run `git fetch origin && git checkout --detach "$(gh pr view <PR> --json mergeCommit --jq .mergeCommit.oid)"`, then step 3 again.
5. Run `git rev-parse HEAD && git status --porcelain && git merge-base --is-ancestor HEAD origin/main && echo on-main`. Expected result: the PR's merge commit, nothing else, and `on-main`.

### Freeze and thaw deployments

Freeze the workflow and cell upgrades before the switch or rollback reads the
cluster. A completed workflow can leave an image for cellctl to roll out later.
Keep the freeze through recovery. Thaw when the procedure ends or a preflight
stops it.

1. Note the workflow's state: `gh api repos/substrate-systems/evermatter/actions/workflows/cloud-deploy.yml --jq .state`.
2. If it is `active`, disable it: `gh workflow disable cloud-deploy.yml -R substrate-systems/evermatter`.
3. List its unfinished runs by GitHub status. An empty result counts only if all requests succeed.

   ```bash
   (for status in requested queued waiting pending in_progress; do gh api --paginate "repos/substrate-systems/evermatter/actions/workflows/cloud-deploy.yml/runs?status=$status&per_page=100" --jq '.workflow_runs[] | [.id, .status] | @tsv' || exit; done)
   ```
4. Cancel each run that has not started: `gh run cancel <databaseId> -R substrate-systems/evermatter`. Wait for a run that is `in_progress` to end.
5. Repeat step 3 until it prints nothing, and confirm that no host join or playbook of yours is running.
6. Follow [Pause cell upgrades](#pause-cell-upgrades) and keep its record for thaw.
7. Read cellctl's heartbeat in a server admin session. Follow [Cloud operator access](cloud-operator-access.md).

   ```bash
   sudo k3s kubectl --request-timeout=10s --namespace exomem-cloud exec deployment/cellctl -- python3 -c 'import os; print(os.stat(os.environ["CELLCTL_HEARTBEAT_PATH"]).st_mtime_ns)'
   ```

8. Repeat step 7 until the value changes. The pass that could have read the unpaused state has now ended.
9. Check both sources for upgrades and restores. The StatefulSet can record a hold before the database does.

   ```bash
   (set -o pipefail; sudo k3s kubectl get statefulsets --all-namespaces --selector app.kubernetes.io/name=exomem-cell --output json | jq -r '.items[] | .metadata.annotations["exomem.io/hold"] as $hold | select($hold == "upgrade" or $hold == "restore") | [.metadata.labels["exomem.io/cell"], $hold, .metadata.annotations["exomem.io/upgrade-phase"], .spec.replicas, .status.replicas, (.status.observedGeneration == .metadata.generation)] | @tsv')
   ```

   ```sql
   SELECT EXISTS (SELECT 1 FROM exomem_cloud_cells WHERE hold_kind = 'upgrade') AS has_upgrade,
          EXISTS (SELECT 1 FROM exomem_cloud_cells WHERE hold_kind = 'restore') AS has_restore;
   ```

10. Before the switch, wait for an empty StatefulSet result and two false database values.
11. Before rollback, list holds in database pages. Start psql with `after_cell` empty.

    ```sql
    SELECT cell_id, hold_kind FROM exomem_cloud_cells
    WHERE cell_id > :'after_cell' AND hold_kind IN ('upgrade', 'restore')
    ORDER BY cell_id LIMIT 100;
    ```

12. Repeat the page from its last cell until it returns no rows.
13. Before rollback, wait for active upgrades to finish. A stopped
    [forward-only hold](cloud-platform-deploy.md#end-a-forward-only-hold) can
    stay if its StatefulSet shows phase `forward-only-held`, both replica
    counts at zero, and the generation check `true`.
14. For rollback, record any restore holds and leave them in place. A restore
    may need the network that the rollback repairs. Check those holds again
    after the network checks pass.

If a freeze step fails before convergence, stop and thaw using the saved
state. Do the same if the heartbeat or holds do not settle within the window.
If a rollback follows a failed switch in the same window, keep the original
freeze and its record through rollback.

To thaw:

1. If this freeze left cell upgrades already paused, go to step 6.
2. Confirm that step 8 passed.
3. Repeat both checks in step 9. Wait until neither source reports an upgrade hold.
4. If an upgrade hold remains or either check fails, leave cell upgrades paused and record the reason for recovery.
5. Otherwise, follow [Resume cell upgrades](#resume-cell-upgrades) using the saved record.
6. If the workflow was active before the freeze, enable it: `gh workflow enable cloud-deploy.yml -R substrate-systems/evermatter`.

#### Pause cell upgrades

1. As the control database owner, pause cell upgrades. Save the returned reason and cell, if any.

   ```sql
   UPDATE exomem_cloud_rollout SET paused = true WHERE id = 1 AND NOT paused RETURNING error_code, held_cell_id;
   ```

2. Confirm that the rollout row exists and `paused` is true.

   ```sql
   SELECT paused, error_code FROM exomem_cloud_rollout WHERE id = 1;
   ```

#### Resume cell upgrades

If the pause update returned a row, restore the previous state. Keep any pause
that cellctl set for a new reason during the operation.

1. In psql as the control database owner, set `prior_code` and `prior_cell` from the saved row. Use empty strings for nulls.
2. Resume cell upgrades if the reason cleared or still matches the saved row.

   ```sql
   UPDATE exomem_cloud_rollout
   SET paused = false
   WHERE id = 1 AND paused
     AND (error_code IS NULL OR (error_code, held_cell_id) IS NOT DISTINCT FROM
          (nullif(:'prior_code', ''), nullif(:'prior_cell', '')))
   RETURNING paused;
   ```

3. If the update returns no row, read the current state from step 2 of
   [Pause cell upgrades](#pause-cell-upgrades). Leave a new pause in place.

### Roll the backend back

Roll back in an operator window when the switch fails its checks. After the
switch, roll back in two cases of
[Check an agent's join after the switch](#check-an-agents-join-after-the-switch):
a run cannot return a reverted server and every later agent to WireGuard, or pod
traffic between nodes still fails after you remove a newly joined agent.
Open the rollback PR and get its review and CI before the switch window. The
repository merges by squash only, so stack the PR on the switch PR's final
head, as one commit: its diff is then the rollback alone. If the switch PR's
head changes later, rebase the rollback commit onto it. Right after the switch merges, move the
PR onto `main` with [Move the rollback PR onto main](#move-the-rollback-pr-onto-main),
so that its CI runs during the switch's checks. A failed switch then waits
only for that CI run and the merge. A switch that passed leaves the PR as a
draft. To roll back later, rebase it onto `main` in its own checkout, and get
its review and CI before the window. The PR stays a draft until step 2 below.
The rollback is a reviewed commit that
sets `k3s_flannel_backend` back to `vxlan` and keeps `k3s_flannel_mtu` set.
Keep `k3s_cluster_signing_duration: 1h` in the maintained group variables; step
1 of [Select the merged commit](#select-the-merged-commit) copies them in. A run then writes the
flannel configuration with `Type: vxlan`, admits UDP 8472 from each other node
and deletes the rules for 51830. It recreates the device: it deletes
`flannel-wg` and `flannel.1`, and K3s creates `flannel.1` again.

Prepare the checkout and inventory with steps 1 to 3 of
[Select the merged commit](#select-the-merged-commit). Open an admin session
on the server named by that inventory. Record the expected serving cells and
their nodes from the cell placement records. For local storage, use the
bound volume's node affinity as in [Remove the host](#remove-the-host).
Include the node that prompted rollback even if its serving pod is gone.

1. Freeze deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments). Start no platform deploy, cell image release, host join or other playbook until the last step is done.
2. Merge the rollback commit:
   1. Check that the rollback PR targets `main`: `gh pr view <rollback PR> --json baseRefName --jq .baseRefName`. If it prints another branch, follow [Move the rollback PR onto main](#move-the-rollback-pr-onto-main) first, because a merge now would land on the switch branch.
   2. Mark the PR ready, because GitHub does not merge a draft: `gh pr ready <rollback PR>`.
   3. Merge the PR, then run steps 4 and 5 of [Select the merged commit](#select-the-merged-commit).
3. Converge every node in one run, with the backend change flag that lets it change the backend each node runs: `infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml "${fleet_vars[@]}" --k3s-flannel-backend-change`. `site.yml` checks every node's backend and converges every node's firewall first, then the server, then each agent one at a time. Pod traffic between the server and an agent stops until that agent's run ends. *Rehearsed: k3s-link check 17.*
4. Read every node's flannel backend with the command of step 9 of [Switch the flannel backend](#switch-the-flannel-backend). *Rehearsed: k3s-link check 17.*
5. On each node, read the device: `ssh exomem-admin@<node> 'cat /sys/class/net/flannel.1/mtu; grep FLANNEL_MTU /run/flannel/subnet.env; ls /sys/class/net'`. *Rehearsed: k3s-link check 17.*
6. On each node, list the firewall rules, then list the cell pods, with the commands of steps 11 and 12 of [Switch the flannel backend](#switch-the-flannel-backend).
7. Check pod traffic from cellctl to each expected node outside its own node.
   1. In the server admin session, list serving pods and cellctl:
      `sudo k3s kubectl get pods --all-namespaces --selector app.kubernetes.io/name=exomem-cell --field-selector metadata.name=cell-0 --output wide`
      and `sudo k3s kubectl get pods --namespace exomem-cloud --selector app.kubernetes.io/name=cellctl --output wide`.
   2. Compare the pod list with the placement record. Mark missing or held cells as unverified, and keep their recovery separate.
   3. On each expected node outside cellctl's node, pick a ready cell pod with an IP. If none is available, mark that node's cross-node check unverified.
   4. In the server admin session, set `pod_ip` to the chosen pod's IP and run the health check. Expect HTTP 200 on each checked node.

      ```bash
      sudo k3s kubectl --namespace exomem-cloud exec deployment/cellctl -- python3 -c 'import sys, urllib.request; print(urllib.request.urlopen(sys.argv[1], timeout=10).status)' "http://${pod_ip}:8766/health/ready"
      ```

      The cell's network policy permits this request from cellctl.
      *The rehearsal checks the link with retained pods and mixed MTUs (k3s-link check 17).*
8. Restart nothing: a pod that started under WireGuard has the smaller pod MTU, 1320, which fits the VXLAN path.
9. When steps 4 to 7 pass, move to `main` in the checkout that you run the gate from, and confirm that it carries the rollback: `git fetch origin && git checkout --detach origin/main && grep -x 'k3s_flannel_backend: vxlan' infra/ansible/roles/k3s/defaults/main.yml`. The next routine gate run then requests the backend that the nodes run.
10. Thaw deployments with [Freeze and thaw deployments](#freeze-and-thaw-deployments).
11. If `docs/cloud-security-model.md` or the [privacy page](https://evermatter.ai/privacy) states that pod traffic between nodes is encrypted, correct each in a reviewed change. The privacy page lives in a separate repository. Name the rollback, its date and VXLAN as the backend.

If the run fails at a node's device check, it stops before the nodes after it,
while every firewall already admits VXLAN. If that node has neither device
(`ls /sys/class/net`), restart K3s on it (`k3s` on the server, `k3s-agent` on
an agent). Then run step 3 again for the whole fleet, which recreates a device
that differs from the configuration, and repeat steps 4 to 7: the rerun may
skip the device check, so steps 4 and 5 decide, and a missing device fails the
recovery even when the rerun succeeds. If the device check fails again, stop the
window: keep every other playbook stopped, and read `sudo journalctl -u k3s` (`k3s-agent` on an
agent) on that node for flannel's error before you change anything else.

If the run stops at any other task, fix the cause that the task names, then
run step 3 again for the whole fleet. Keep deployments frozen meanwhile.

Expected result: step 4 prints `vxlan` for every node. Step 5 prints `1350`
and `FLANNEL_MTU=1350`, and no `flannel-wg` in the device list. Step 6 shows
one rule on 8472 for each other node and none on 51830, and every cell pod
running and ready, apart from the held cells in the recovery record. Step 7
prints `200` where it verifies the link. Step 9 prints
`k3s_flannel_backend: vxlan`. Carry any missing cell or unverified
node into recovery before closing the rollback.

#### Move the rollback PR onto main

Run this right after the switch PR merges, while the rollback PR is still
stacked on the switch branch. Run it in a separate checkout or worktree that
holds the rollback branch, never in the selected checkout of
[Select the merged commit](#select-the-merged-commit). The rebase checks the
rollback branch out, so the switch's next converge would run from it. The PR
stays a draft here: only step 2 of [Roll the backend back](#roll-the-backend-back)
marks it ready.

1. Rebase the rollback commit, which is the branch's last and only own commit, onto `main`: `git fetch origin && git rebase --onto origin/main <rollback branch>~1 <rollback branch>`.
2. Retarget the PR: `gh pr edit <rollback PR> --base main`.
3. Push the rebased branch, which starts its CI: `git push --force-with-lease origin <rollback branch>`.

Expected result: the PR targets `main`, is still a draft, its CI runs, and its diff holds only
the rollback commit, which sets `k3s_flannel_backend: vxlan`. If the diff lacks
that line, the branch held more than one commit: do not merge it.

## Add the host

Describe the host in a private JSON file. It is never committed:

```json
{
  "exomem-agent-dx1": {
    "ipv4": "203.0.113.40",
    "admin_address": "100.64.0.40",
    "private_ip": "10.50.2.40",
    "link": "vswitch",
    "data_disks": [
      "/dev/disk/by-id/nvme-SAMSUNG_A-part4",
      "/dev/disk/by-id/nvme-SAMSUNG_B-part4"
    ]
  }
}
```

Then generate the inventory and converge every node, from a
[checked checkout](cloud-platform-deploy.md#check-the-checkout). Never
pass `--limit`: every node must learn the new peer, and the join checks that it
did.

```bash
terraform -chdir=infra/terraform/foundation output -json > /run/user/$UID/foundation.json
chmod 0600 /run/user/$UID/foundation.json
infra/scripts/generate_ansible_inventory.py /run/user/$UID/foundation.json \
  infra/ansible/inventory.yml --user exomem-admin \
  --admin-addresses "${EVERMATTER_ADMIN_ADDRESSES:?private NetBird address map required}" \
  --dedicated-hosts "${EVERMATTER_DEDICATED_HOSTS:?private dedicated host list required}"
fleet_vars_text="$(infra/scripts/active_ansible_vars.py hosted-node)"
mapfile -t fleet_vars <<< "${fleet_vars_text}"
infra/scripts/ansible_with_sops.sh --inventory infra/ansible/inventory.yml "${fleet_vars[@]}"
```

`active_ansible_vars.py` passes the version of each hosted-node Ansible
variable that `infra/contracts/active-ansible-selection-v1.json` selects: the
tokens, the etcd keys, the Tang keys and each dedicated host's passphrase. It
refuses when a selected version's file is missing. A version that is escrowed
but not selected is never passed.

The first run fixes the thin pool's geometry: 64 KiB chunks, and 64 bytes of
metadata per chunk computed from the pool's size. Above about 15.8 TiB of pool,
the metadata stops at LVM's 15.81 GiB limit; set a larger
`dedicated_host_thin_chunk_kib` in `group_vars/hosted_nodes.yml` before that run.

Every later `site.yml` run needs the Tang keys and every dedicated host's
passphrase. Each run proves that the escrowed passphrase still opens the array
and that Tang still unlocks it.

If this run is the first with an agent token selected, it restarts the K3s
server with that token. Run steps 4 to 6 of
[Rotate the agent token](#rotate-the-agent-token) straight after it, before
anything else restarts the server, with step 6's first-selection credentials.

A WireGuard host's public key goes in the host list, so that a run limited to
the server can configure the host as a peer without reaching it. After the
host's first join, and after each rotation of its key:

1. Copy the key from the run's output line `Record <key> as exomem-agent-dx1's wireguard_public_key`.
2. Add `"wireguard_public_key": "<key>"` to the host's entry in the host list.
3. Regenerate the inventory as above.

Expected result: the next run prints no `Record` line for the host. If the
host's own key no longer matches its record, the run stops before it configures
any peer, and prints the host's key to record.

## Verify

```bash
ssh exomem-admin@100.64.0.40 'cat /proc/mdstat; sudo cryptsetup status exomem_cells; sudo clevis luks list -d /dev/md/exomem-cells; sudo vgs cells; sudo lvs cells'
ssh exomem-admin@100.64.0.40 'systemctl is-active exomem-cells-ready.service k3s-agent.service'
kubectl get node exomem-agent-dx1 -o jsonpath='{.metadata.annotations.capacity\.topolvm\.io/thin}'
```

The array is a clean or resyncing RAID1, `exomem_cells` is an active LUKS2
mapping, Clevis lists one `tang` binding to the server's private address, and
`cells/pool0` is a thin pool. The node annotation is a positive byte count.
Then reboot the host once and check that it comes back with K3s running and no
operator action.

Once the cluster runs flannel's `wireguard-native` backend, also run
[Check an agent's join after the switch](#check-an-agents-join-after-the-switch).

## Unlock by hand

A rebooting agent waits for Tang. If Tang is down, the host still boots to
NetBird, and K3s waits in `exomem-cells-ready.service`. Unlock with the
escrowed passphrase. It travels from SOPS to the host over SSH and is never
shown:

```bash
sops decrypt --extract '["passphrase"]' \
  infra/secrets/escrow/recovery-passphrase-exomem-agent-dx1.v1.sops.json \
  | ssh exomem-admin@100.64.0.40 'sudo cryptsetup open --key-file=- /dev/md/exomem-cells exomem_cells'
```

`exomem-cells-ready.service` waits for the `exomem_cells` mapping, then
activates the `cells` volume group, and K3s starts after it. A `site.yml` run
does the same unlock. Check the result:

```bash
ssh exomem-admin@100.64.0.40 'systemctl is-active exomem-cells-ready.service k3s-agent.service'
```

Expected result: the command prints `active` twice.

## Tang lost or replaced

If the server is rebuilt, `site.yml` reinstalls the escrowed Tang keys. Every
existing binding keeps working, and nothing is rebound.

If the Tang keys themselves are lost:

1. Escrow a new key set as the next version, as in Preconditions, with `--version v2`.
2. In a reviewed commit, set `ansible.hosted-node.tang-keys.active` to `v2` in `infra/contracts/active-ansible-selection-v1.json`.
3. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run `site.yml` as in Add the host.
4. On each dedicated host, list the bindings: `sudo clevis luks list -d /dev/md/exomem-cells`.
5. Remove the binding the role replaced: `sudo clevis luks unbind -d /dev/md/exomem-cells -s <old slot> -f`.

Expected result: each host lists one `tang` binding, and `site.yml` reports no
change. In step 3, each host's role finds that its binding no longer unlocks,
and binds again with its passphrase.

## Rotate the Tang keys

Tang keeps a key it no longer advertises as a hidden `.jwk` file, and still
answers recovery requests with it. Old bindings therefore keep unlocking until
you delete those files.

1. Escrow a new key set as the next version, as in Preconditions, with `--version v2`.
2. In a reviewed commit, set `ansible.hosted-node.tang-keys.active` to `v2` in `infra/contracts/active-ansible-selection-v1.json`.
3. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run `site.yml` as in Add the host. The server now advertises the v2 keys.
4. Compute the new signing key's thumbprint on your machine. Only the thumbprint is printed:

   ```bash
   thp=$(sops decrypt --extract '["jwks"]' infra/secrets/escrow/tang-keys.v2.sops.json \
     | jq -c '.keys[] | select(.alg == "ES512")' | jose jwk thp -i- -a S256)
   ```

5. On each dedicated host, note the current Tang slot: `sudo clevis luks list -d /dev/md/exomem-cells`.
6. Bind a new slot pinned to the new key. The passphrase travels from SOPS over SSH:

   ```bash
   sops decrypt --extract '["passphrase"]' \
     infra/secrets/escrow/recovery-passphrase-exomem-agent-dx1.v1.sops.json \
     | ssh exomem-admin@100.64.0.40 \
       "sudo clevis luks bind -f -d /dev/md/exomem-cells -k - tang '{\"url\":\"http://10.50.1.10:7500\",\"thp\":\"$thp\"}'"
   ```

7. Remove the slot you noted in step 5: `sudo clevis luks unbind -d /dev/md/exomem-cells -s <old slot> -f`.
8. When every host is rebound, delete the hidden keys on the server: `sudo find /var/lib/tang -name '.*.jwk' -delete`.
9. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run `site.yml` again.

Expected result: step 9 reports no change on any dedicated host. A host you
missed fails its Tang test in step 9, and binds again from its passphrase.
Until then, it needs a manual unlock after a reboot. If the key directory is
not `/var/lib/tang`, `systemctl cat tangd@.service` shows it.

## Replace a failed disk

`site.yml` reports a degraded array but does not repair it. cellctl emails
`cell-array-degraded` while any md array on a dedicated host is inactive, has a
failed member, or has fewer active members than it requires. The email names no
host: `kubectl -n exomem-cloud logs deployment/cellctl | grep cell-array-degraded`
lists the nodes. After the provider swaps the disk, run these steps on the
host. `<new>` and `<surviving>` are whole disks, for example `/dev/nvme1n1` and
`/dev/nvme0n1`.

1. Identify the new disk and the surviving disk: `ls -l /dev/disk/by-id/` and `cat /proc/mdstat`.
2. Copy the surviving disk's partition table onto the new disk. The `--replicate` value is the target:
   `sudo sgdisk --replicate=/dev/<new> /dev/<surviving>`.
3. Give the copy its own GUIDs: `sudo sgdisk --randomize-guids /dev/<new>`.
4. For each OS array in `/proc/mdstat` that lost a member, add the new disk's matching partition:
   `sudo mdadm --manage /dev/<md array> --add /dev/<new partition>`.
5. Add the new data partition to the cell array:
   `sudo mdadm --manage /dev/md/exomem-cells --add /dev/disk/by-id/<new disk>-part4`.
6. If `/proc/mdstat` shows no array for the EFI system partition, copy that partition. The `of=` value is the new one:
   `sudo dd if=/dev/<surviving ESP> of=/dev/<new ESP> bs=4M`.
7. Install the boot loader on the new disk. On UEFI, run `sudo dpkg-reconfigure grub-efi-amd64` and select both ESPs.
   On BIOS boot, run `sudo grub-install /dev/<new>`.
8. Replace the old disk's ID in `data_disks` in the host list, and regenerate the inventory.
9. If the host joins over WireGuard, delete its key with `sudo rm /etc/wireguard/wgexomem.key`. Then, from a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run `site.yml` without `--limit`.
10. If the host list records the host's WireGuard key, step 9 stops and prints the new key. Record it as in [Add the host](#add-the-host), and run `site.yml` again.

Expected result: `cat /proc/mdstat` shows every array rebuilding, then `[UU]`.
A `RESOLVED: cell-array-degraded` email follows within a few minutes of the
rebuild finishing. After the last `site.yml` run, every peer holds the host's new public key and the tunnel is up.
The removed disk held the old WireGuard key, the agent token
(`/etc/rancher/k3s/join-token`) and the agent's kubelet client certificate
unencrypted. Unless the provider confirms that it destroyed the disk,
[rotate the agent token](#rotate-the-agent-token), then
[the client CA](#rotate-the-client-ca).

## Thin pool at 80%

cellctl emails `thin-pool-high` while the data use or the metadata use of any
dedicated host's thin pool is at or above 80%. The email names no host. cellctl
reads TopoLVM's `topolvm_thinpool_data_percent` and
`topolvm_thinpool_metadata_percent` for the `thin` device class, once a minute.

1. List the hosts that fire: `kubectl -n exomem-cloud logs deployment/cellctl | grep thin-pool-high`.
2. Read the pool on that host: `sudo lvs --options lv_name,lv_size,data_percent,metadata_percent cells`.
3. If `pool0` shows metadata use at or above 80%, grow its metadata: `sudo lvextend --poolmetadatasize +<size>G cells/pool0`.
   The volume group keeps twice the metadata size free for this, and LVM stops at 15.81 GiB.
4. If `pool0` shows data use at or above 80%, delete the cells you no longer need, as in [cloud-cell-deletion.md](cloud-cell-deletion.md).
   The pool cannot grow, because it fills the array.

Expected result: `lvs` shows both percentages below 80 for `pool0`, and a
`RESOLVED: thin-pool-high` email follows within a few minutes.

## Cell unavailable

cellctl emails `cell-unavailable` while any serving cell has been unready for
`alerts.pending_operation_warn_seconds` in `infra/contracts/observability-v1.json`.
A serving cell is wanted `running` or `read_only` and is under no hold: no upgrade,
backup, restore or move. The alert covers every such cell, on a dedicated host or
not. A full volume, a crash loop and a lost node all raise it. cellctl counts from
the first pass that sees the cell unready, so a cellctl restart delays the email
by up to that threshold. The email names no cell.

1. List the cells that fire: `kubectl -n exomem-cloud logs deployment/cellctl | grep cell-unavailable`.
2. Set `CELL_ID` to a listed cell, then read the pod's IP and node: `kubectl -n "exo-cell-$CELL_ID" get pod cell-0 --output wide`.
3. If the pod has no IP, read why: `kubectl -n "exo-cell-$CELL_ID" describe pod cell-0`.
4. On that node, read the readiness reasons: `curl --silent --max-time 10 "http://<pod IP>:8765/health/ready"`.
   The `reasons` array names what blocks readiness, such as `retrieval_unavailable`.
5. If a reason points at the vault or its indexes, read the volume's free space on the node:
   `sudo df -h "/var/lib/kubelet/pods/<pod uid>/volumes/kubernetes.io~csi/<pv name>/mount"`.
   The pod UID is `kubectl -n "exo-cell-$CELL_ID" get pod cell-0 --output jsonpath='{.metadata.uid}'`.
   The PV name is `kubectl -n "exo-cell-$CELL_ID" get pvc cell-data --output jsonpath='{.spec.volumeName}'`.
6. If the volume is full, follow [Cell disk low](#cell-disk-low). Otherwise fix the reason that step 4 shows.

Expected result: the cell answers `200` on `/health/ready`, and a
`RESOLVED: cell-unavailable` email follows within a few minutes.

## Cell disk low

cellctl emails `cell-disk-low` while any serving cell had less than
`alerts.pvc_reserved_free_bytes` free at its last backup report. The key is in
`infra/contracts/observability-v1.json`. The report is the backup Job's own
reading of the cell's volume. It comes hourly for a cell on local storage and
nightly for every other cell, so the email can follow a full disk by up to a day.
A cell that is unready takes no backup, so `cell-unavailable` is the alert that
catches it. cellctl keeps the reading in memory only. After a restart, the alert
cannot resolve until each cell has a new report. The email names no cell.

1. List the cells that fire: `kubectl -n exomem-cloud logs deployment/cellctl | grep cell-disk-low`.
2. For each listed cell, raise `storage_gib` as in step 2 of [cloud-operator-import.md](cloud-operator-import.md#2-size-the-cell).
   The volume cannot shrink, so size for the vault's growth and not only for today's use.
3. Confirm that the claim grew: `kubectl -n "exo-cell-$CELL_ID" get pvc cell-data --output jsonpath='{.status.capacity.storage}'`.
4. On local storage, cellctl already grows a cell past 80% use. A cell that still fires is at its cap, or its node has no room.
   `storage-growth-blocked` fires with it.

Expected result: the claim shows the new size, and a `RESOLVED: cell-disk-low`
email follows the cell's next backup report.

## Cell recall lagging

cellctl emails `cell-recall-lagging` while any serving cell's recall serves a
catalogue that has not advanced for `alerts.recall_lag_warn_seconds` in
`infra/contracts/observability-v1.json`. Writes still work, and recall still
answers, but from the catalogue it last published, so new notes are missing from
search. The cell stays ready, so `cell-unavailable` does not fire. The email names no cell.

cellctl reads each serving cell's readiness once a minute on the cell's
health-only port, 8766. That port answers only `GET /health/ready`, with the
same answer as port 8765. The alert fires when `retrieval.state` is `lagging`
and `retrieval.catalogue_unchanged_seconds` is at or above the threshold. The
cell counts that age from when its own process first saw the catalogue, so a
cell restart starts it again from zero, and a cellctl restart does not.

cellctl keeps the last definite reading of each serving cell: lagging past the
threshold, or `retrieval.state` `ready`, which means that the catalogue has
caught up. A younger lag, a cell with no ready pod and a cell that does not
answer keep that cell's last reading. The alert resolves when the last reading
of every serving cell is `ready`. After a cellctl restart, the alert sends no
resolution until cellctl has a reading for every serving cell.

Do not restart the cell to clear the alert. A lagging cell still serves writes
and recall. A restarted cell stays unready until it has warmed again, and its
age starts again from zero, so you lose the measure of the stall.

1. List the cells that fire: `kubectl -n exomem-cloud logs deployment/cellctl | grep cell-recall-lagging`.
2. Set `CELL_ID` to a listed cell, then read the pod's IP and node: `kubectl -n "exo-cell-$CELL_ID" get pod cell-0 --output wide`.
3. On that node, read the cell's readiness: `curl --silent --max-time 10 "http://<pod IP>:8766/health/ready"`.
   `retrieval.lagging_scopes` names the scopes whose catalogue trails, and `retrieval.repair` shows the lexical repair.
4. If `retrieval.repair.phase` is not `idle`, read the answer again in ten minutes, and wait while the repair runs.
5. If `cell-disk-low` also lists this cell, follow [Cell disk low](#cell-disk-low).
6. Otherwise, save the readiness answer and the cell's log, and file the stall as a defect: `kubectl -n "exo-cell-$CELL_ID" logs cell-0 --since=1h`.

Expected result: the cell's readiness shows `retrieval.state` `ready`, and a
`RESOLVED: cell-recall-lagging` email follows within a few minutes. If no email
follows, the cellctl log names the serving cells that cellctl could not read.

## Cell originals damaged

cellctl emails `cell-originals-damaged` while any serving cell's readiness
answer counts a stored original that is missing or damaged with no matching copy.
The cell checks its stored originals in the background and restores a damaged
one from a matching copy by itself. A restored original reaches only the owner.
The cell stays ready, so `cell-unavailable` does not fire. The email names no cell.

cellctl reads the count from the same readiness answer as
[Cell recall lagging](#cell-recall-lagging): `originals.state` and
`originals.unresolved`. The answer names no file. A cell reads `unknown` before
its first fixity pass, and `off` while `EVERMATTER_DISABLE_ORIGINAL_FIXITY=1` is set.
It also reads `unknown`, with `originals.last_pass_at`, when its last pass is
older than three pass intervals. Each of these keeps that cell's last reading,
so the alert cannot resolve until every serving cell has a `measured` reading.

1. List the cells that fire: `kubectl -n exomem-cloud logs deployment/cellctl | grep cell-originals-damaged`.
2. Set `CELL_ID` to a listed cell, then read the pod's IP and node: `kubectl -n "exo-cell-$CELL_ID" get pod cell-0 --output wide`.
3. On that node, read the count: `curl --silent --max-time 10 "http://<pod IP>:8766/health/ready"`. Expect `originals.unresolved` above zero.
4. Tell the owner. Their attention items name each original, its state and the candidate copies the cell found.
5. If the owner asks for a backed-up copy, follow [Restore one original](cloud-operator-restore.md#restore-one-original).

Expected result: after the cell's next fixity pass, up to one hour, the cell's
readiness shows `originals.unresolved` `0`. A `RESOLVED: cell-originals-damaged`
email follows within a few minutes of that pass.

## Break-glass overdue

cellctl emails `break-glass-overdue` while a break-glass binding stays more than
`breakGlass.overdueAfterMinutes` (5 by default) past its TTL. A working reaper
deletes each binding within one of its periods (`breakGlass.reaperPeriodSeconds`),
so the alert means that the reaper has stopped, crashes or is refused. Until it
runs again, every session that the opening started in that namespace stays open.
The email names no binding, and cellctl logs the overdue list only when it changes,
so a log read can show nothing while the alert stands. Step 1 lists them through the API.
[cloud-operator-access.md](cloud-operator-access.md#break-glass-mint-a-one-hour-identity)
says how an opening ends. Run this procedure on the node with its admin kubeconfig.

1. List the deployed break-glass bindings with their creation times and TTLs.

   ```bash
   admin() { k3s kubectl --kubeconfig "${ADMIN_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}" "$@"; }
   settings=$(admin -n exomem-platform get configmap exomem-break-glass -o json) &&
   ttl_label=$(jq -er '.data.ttlLabel | select(length > 0)' <<< "$settings") &&
   role=$(jq -er '.data.role | select(length > 0)' <<< "$settings") &&
   max_ttl=$(jq -er '.data.maxTtlSeconds | tonumber' <<< "$settings") &&
   bindings=$(admin get rolebindings --all-namespaces --selector="$ttl_label" -o json) &&
   printf 'Maximum TTL is %s seconds.\n' "$max_ttl" &&
   jq -r --arg label "$ttl_label" --arg role "$role" '
     .items[] | select(.roleRef.kind == "ClusterRole" and .roleRef.name == $role) |
     [.metadata.namespace, .metadata.name, .metadata.creationTimestamp, .metadata.labels[$label]] | @tsv
   ' <<< "$bindings"
   ```

   A binding expires at its creation time plus the lower of its TTL and the printed maximum.
   It is overdue after `breakGlass.overdueAfterMinutes` more minutes.
2. Check the reaper: `admin -n exomem-cloud get deployment exomem-break-glass-reaper`.
3. Read why it does not end them: `admin -n exomem-cloud logs deployment/exomem-break-glass-reaper --since=1h`.
4. If the Deployment shows no ready pod, fix the reason that `admin -n exomem-cloud describe deployment exomem-break-glass-reaper` shows.
5. If the reaper runs and logs `was not fully ended`, fix the API error that the line names.
6. If the reaper cannot run soon, agree a restart window with the recovery operator for each affected namespace.
   Finish or pause recovery safely. Keep new openings paused in that namespace until steps 7 and 8 are done.
7. Immediately before each restart, repeat step 1 and check every opening in the namespace.
   Proceed only if the list still shows an overdue binding and every binding there has expired.
   Run `admin -n <namespace> delete pods --all` to end the sessions.
   Admission lets only the reaper delete the bindings, so they stay until the reaper runs.
8. If the restart happened before the last affected certificate expired, repeat step 7 after that expiry.
   Check certificate expiry against the fresh binding list before deleting pods again.
   Use the `notAfter` time printed by the mint for each opening. If the time is unavailable, wait 61 minutes from that binding's creation time. The mint checks the certificate's maximum lifetime before creating its bindings.

Expected result: the reaper logs `deleted <n> binding(s)`, step 1 lists no overdue binding,
and a `RESOLVED: break-glass-overdue` email follows within a few minutes.

## Etcd snapshots stale

cellctl emails `etcd-snapshots-stale` while the newest usable K3s etcd snapshot on a node, or the newest copy in the
snapshot bucket, is older than `alerts.etcd_snapshot_warn_age_seconds` in `infra/contracts/observability-v1.json`.
It also fires while no usable record of either kind exists. The bound is 7200 seconds, four of K3s's 30-minute
snapshot intervals, so one restart or one slow upload alone does not fire it. A usable record has `readyToUse` and a
creation time. A failed snapshot or upload leaves a record that does not count. The email names neither kind. When
cellctl cannot list the records, it leaves the alert as it stands and logs the error. A lost server restores from the
newest snapshot ([cloud-node-loss.md](cloud-node-loss.md)), so each stale hour widens what a restore loses. A new
cluster raises the alert until its first snapshot and upload finish, up to 30 minutes after K3s starts; step 5 takes
that snapshot at once. Run steps 2 to 5 on the K3s server.

1. Read what cellctl saw: `kubectl -n exomem-cloud logs deployment/cellctl | grep etcd-snapshots-stale`. A line with `could not be listed` names the API error to fix first.
2. List the newest records. Each line shows the creation time, `bucket` or `node`, readiness and the error.

   ```bash
   k3s kubectl --kubeconfig "${ADMIN_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}" get etcdsnapshotfiles.k3s.cattle.io -o json |
   jq -r '.items | sort_by(.status.creationTime) | .[-12:][] |
     [.status.creationTime, (if .spec.s3 then "bucket" else "node" end), (.status.readyToUse | tostring), (.status.error.message // "")] | @tsv'
   ```

3. If no new record appears, the schedule stopped. Read `systemctl status k3s` and `journalctl -u k3s --since "3 hours ago" | grep -i snapshot`.
4. If `node` records are new and `bucket` records are not ready, the upload fails. Read the error column, then check the bucket, its endpoint and the upload key in `/etc/rancher/k3s/etcd-s3.env`. [Rotate the server token and etcd upload key](#rotate-the-server-token-and-etcd-upload-key) replaces the key.
5. After the fix, take a snapshot now: `sudo /usr/local/sbin/exomem-k3s-etcd-snapshot save --name alert-check`.

Expected result: step 2 lists a new `node` and a new `bucket` record, both with `true`. A
`RESOLVED: etcd-snapshots-stale` email follows within about ten minutes.

## Move a cell to a new claim

A planned move takes a serving cell off its volume without losing a write.
cellctl stops the cell and takes a fresh stopped backup of its volume. It then
keeps the old volume as the rollback copy, restores the backup into a new claim
on the local class, and starts the cell only after the restore succeeds. The
cell is down from the stop until it is ready again.

Use it to migrate cells from Hetzner volumes after the cutover (OpenSpec task
7.2): the owner's cell first, then the rest one at a time, each accepted before
the next. `remove-agent.yml` uses the same move for the cells of an agent it
removes.

Preconditions:

- `cellStorage.local.enabled` is true. Without it, cellctl ignores the mark.
- A local node other than the cell's own has room for the cell.
- The cell is not in another hold: no upgrade, backup or restore runs on it.
  A move waits for an hourly backup to end.
- To move a cell off a local node, cordon that node first with
  `kubectl cordon "$NODE"`, or the new claim can land on it again. A cell on a
  Hetzner volume needs no cordon: its node has no local pool.

Steps, with `CELL_ID` set to the cell's ID:

1. Agree the window with the cell's owner. For the owner's cell, agree it
   before the move (OpenSpec task 7.1).
2. Read the volume the cell is on, and record its governance status:

   ```bash
   NS="exo-cell-$CELL_ID"
   VOLUME=$(kubectl get pv "$(kubectl -n "$NS" get persistentvolumeclaim cell-data -o jsonpath='{.spec.volumeName}')" -o jsonpath='{.spec.csi.volumeHandle}')
   kubectl -n "$NS" exec cell-0 -c exomem -- exomem governance-schema status --vault /data/vault --json > "governance-$CELL_ID-before.json"
   ```

   `$VOLUME` must be the row's `volume_id`. A mark naming any other volume moves nothing.
3. Mark the cell:

   ```bash
   kubectl annotate namespace "$NS" "exomem.io/move-volume=$VOLUME"
   ```

4. Watch the row, as the control database owner:

   ```sql
   SELECT hold_kind, observed_state, ready, volume_id, last_backup_at, last_error_code FROM exomem_cloud_cells WHERE cell_id = '<cell id>';
   ```

   Expect `hold_kind` `backup` while the stopped backup runs, then `restore`,
   then no hold, `ready` true and a new `volume_id`. `last_backup_at` moves to
   the time of the backup. Record the time from the mark to `ready`.
5. Accept the cell:
   1. Read its governance status again, as in step 2, into a second file. It must match the first.
   2. Through the owner's Evermatter Cloud connector, ask for a note the vault held before the move. It must answer.
   3. Make one governed write, such as a short note, and read it back.
6. Remove the mark:

   ```bash
   kubectl annotate namespace "$NS" exomem.io/move-volume-
   ```

7. Record the retained volume, the rollback copy until the soak ends. It is the PV whose `volumeHandle` is `$VOLUME`, now `Released` with reclaim policy `Retain`.

Expected result: the cell serves from a new claim on the local class, and its
old volume is retained.

For the owner's cell, check the restart against the existing gate, cellctl's
readiness deadline (`cellctl.upgradeReadyDeadlineMinutes` in
`infra/helm/platform/values.yaml`, 30 minutes by default). The next upgrade
rolls back a cell that is not ready within it after its start. Compare it with
the time from the restore's end to `ready`, which `kubectl -n "$NS" get events`
shows. If the restart comes close to the deadline, raise it (the chart accepts
5 to 120) before the next upgrade. A target that is still rebuilding its
catalogue at the deadline keeps waiting, up to
`cellctl.upgradeRebuildDeadlineMinutes` (240 by default), while its readiness
answer shows the rebuild under way; cellctl's log has one line for each step.
No alert fires while a cell waits out this deadline: `cell-unavailable` skips a
cell under a hold, so a broken image stays down until the restore with only the
rollout pause to show it.

If the move fails:

- `MOVE_BACKUP_FAILED`: the stopped backup failed, and the claim and its
  volume are untouched. The cell stays stopped on its volume until you remove
  the mark (step 6), then starts there as before. If you cordoned its node,
  uncordon it first. cellctl's log names the backup Job's own reason.
- `RESTORE_FAILED` or `RELOCATION_REFUSED`: the move had already retired the
  claim, and its old volume is retained. Follow those codes in
  [cloud-node-loss.md](cloud-node-loss.md#relocate-the-cells-of-a-lost-agent).
- Removing the mark stops a move only until its backup succeeds. After that,
  the move goes on to its restore.

### Roll a moved cell back

Until the soak ends (OpenSpec task 8.1), a moved cell can go back to its
retained volume. It then serves the volume as it was when the move stopped it:
writes it accepted after the move are lost. Run this only when the moved cell
cannot be accepted.

1. Remove the mark. Once the row records the old volume again, a mark still
   naming it would start a new move:

   ```bash
   kubectl annotate namespace "$NS" exomem.io/move-volume-
   ```

2. Uncordon the old volume's node if it is cordoned, as during a host removal. `OLD_PV` is the retained volume you recorded in step 7 of the move. A local volume is pinned to that node, so the cell's pod cannot start there while it is cordoned. A Hetzner volume is pinned to a location, not a node, so `OLD_NODE` stays empty and nothing is uncordoned:

   ```bash
   OLD_NODE=$(kubectl get persistentvolume "$OLD_PV" -o jsonpath='{.spec.nodeAffinity.required.nodeSelectorTerms[*].matchExpressions[?(@.key=="topology.topolvm.io/node")].values[*]}')
   if [ -n "$OLD_NODE" ]; then kubectl uncordon "$OLD_NODE"; fi
   ```

3. Pause cellctl, and stop the cell:

   ```bash
   kubectl -n exomem-cloud scale deployment cellctl --replicas=0
   kubectl -n "$NS" scale statefulset cell --replicas=0
   ```

4. Retain the new volume, and retire its claim. `NEW_PV` is the claim's current volume:

   ```bash
   NEW_PV=$(kubectl -n "$NS" get persistentvolumeclaim cell-data -o jsonpath='{.spec.volumeName}')
   kubectl patch persistentvolume "$NEW_PV" --type=merge --patch '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
   kubectl -n "$NS" delete persistentvolumeclaim cell-data
   ```

5. Free the retained volume, `OLD_PV`, for a new claim: `kubectl patch persistentvolume "$OLD_PV" --type=json --patch '[{"op":"remove","path":"/spec/claimRef"}]'`. Expect its status `Available`.
6. Create claim `cell-data` in `$NS` bound to it: `volumeName: $OLD_PV`, the PV's `storageClassName` and capacity, access mode `ReadWriteOnce`. Expect `Bound`.
7. Release the row's identity by compare-and-set on the new volume's ID, as the control database owner. It must report `UPDATE 1`:

   ```sql
   UPDATE exomem_cloud_cells SET volume_id = NULL WHERE cell_id = '<cell id>' AND volume_id = '<new volume id>';
   ```

8. Resume cellctl: `kubectl -n exomem-cloud scale deployment cellctl --replicas=1`.

Expected result: the cell starts on its old volume, on the uncordoned node
that holds it. Its row records the old volume's ID, its namespace has no
`exomem.io/move-volume` mark, and no new move starts. It passes the acceptance in step 5 of the move. The new volume
stays retained until you delete its PV.

## Move a cell to its own volume key

A cell created before the per-cell class sits on the shared volume key: one passphrase opens every such volume.
A volume's key cannot change in place, so this is a planned move to the per-cell Hetzner class
(`cloudStorage.perCellClassName`, `exomem-cloud-cell-key` by default).
cellctl stops the cell and takes a fresh stopped backup. It retains the old volume and restores the backup into a new claim of the per-cell class.
It starts the cell only after the restore succeeds. Only the passphrase in the cell's own `cell-credentials`
Secret opens the new volume. cellctl derives that passphrase from the cell's root key.
The cell is down from the stop until it is ready again.

Move the owner's cell first, then the rest one at a time, each accepted before the next. The shared passphrase stays in
the chart (Secret `exomem-cloud-volume-encryption`) until no volume uses it. A later change removes it; this procedure does not.

Preconditions:

- The per-cell class exists: `kubectl get storageclass exomem-cloud-cell-key`, or the name set in `cloudStorage.perCellClassName`.
- The cell's row reads `legacy-shared-key`, as the control database owner:

  ```sql
  SELECT custody_observation->>'volume' AS volume, custody_observation->>'compliance' AS compliance, custody_observation->'retained_volumes' AS retained FROM exomem_cloud_cells WHERE cell_id = '<cell id>';
  ```

  A cell that reads `per-cell-key` has its own key already. A cell that reads `unsupported-local` is out of scope: it
  needs the per-volume layer of OpenSpec task 1.6 first.
- No other hold runs on the cell. A move waits until an upgrade, backup or restore on it ends.

Steps, with `CELL_ID` set to the cell's ID:

1. Agree the window with the cell's owner. For the owner's cell, agree it before the move.
2. Run step 2 of [Move a cell to a new claim](#move-a-cell-to-a-new-claim). It sets `NS` and `VOLUME` and saves the governance status before the move.
3. Set the class that the cell moves to, record the old volume's PV for a rollback, and prove the shared-key test on the old volume. Run this step and step 9 from the admin tier: the test reads a Secret in `exomem-platform`, which the routine tier cannot read. Set `NODE_LOGIN` to your administrator login on the node that runs the cell (`kubectl -n "$NS" get pod cell-0 --output wide`):

   ```bash
   set -o pipefail
   CLASS=exomem-cloud-cell-key
   OLD_PV=$(kubectl get persistentvolume -o json | jq -r --arg volume "$VOLUME" '.items[] | select(.spec.csi.volumeHandle == $volume) | .metadata.name')
   shared_key_test() {
     kubectl -n exomem-platform get secret exomem-cloud-volume-encryption -o jsonpath='{.data.encryption-passphrase}' | grep -q . || { echo "stop: cannot read the shared passphrase"; return 90; }
     device="/dev/disk/by-id/scsi-0HC_Volume_$1"
     ssh "$NODE_LOGIN" test -b "$device" || { echo "stop: volume $1 is not attached to this node"; return 91; }
     kubectl -n exomem-platform get secret exomem-cloud-volume-encryption -o jsonpath='{.data.encryption-passphrase}' | base64 -d | ssh "$NODE_LOGIN" sudo -n cryptsetup open --test-passphrase "$device"
     echo "cryptsetup exit status: $?"
   }
   shared_key_test "$VOLUME"
   ```

   Expect one PV name in `$OLD_PV` and `cryptsetup exit status: 0`: the shared passphrase opens the old volume, so the test can tell an open from a refusal. The function feeds the passphrase on standard input without `--key-file`, as the CSI driver does, so no file holds it. Any other result means that step 9 cannot prove the new key: stop and find why before the move.
4. Mark the cell with both annotations in one command. A cell marked only with `exomem.io/move-volume` moves to the local class when local storage is enabled, and a local cell has no per-cell volume key.

   ```bash
   kubectl annotate namespace "$NS" "exomem.io/move-volume=$VOLUME" "exomem.io/move-storage-class=$CLASS"
   ```

5. Watch the row, as in step 4 of the move. Record the time from the mark to `ready` and the volume's size in GiB.
6. Check the retained inventory, as the control database owner:

   ```sql
   SELECT volume_id, relocation_old_volume_id, relocation_accepted_at, custody_observation->>'volume' AS volume, custody_observation->>'compliance' AS compliance, custody_observation->'retained_volumes' AS retained FROM exomem_cloud_cells WHERE cell_id = '<cell id>';
   ```

   Expect `volume_id` to be the new volume, `volume` `per-cell-key`, `compliance` `unmet`, and one retained entry with the old volume's ID and its class `exomem-cloud-encrypted`.
7. Check the volume key. Read the new volume, and the node that runs the cell:

   ```bash
   NEW_VOLUME=$(kubectl get pv "$(kubectl -n "$NS" get persistentvolumeclaim cell-data -o jsonpath='{.spec.volumeName}')" -o jsonpath='{.spec.csi.volumeHandle}')
   kubectl -n "$NS" get pod cell-0 --output wide
   ```

8. Confirm that the cell's own passphrase opens the new volume. The CSI driver opened the volume with the passphrase in the cell's `cell-credentials` Secret, so a cell that reached `ready` in step 5 proves it. Do not read that passphrase yourself.
9. Test the shared passphrase against the new volume, in the shell of step 3. If that shell is gone, run `set -o pipefail` and the `shared_key_test` definition from step 3 again, not the whole step: the old volume is no longer attached. Set `NODE_LOGIN` to the node that step 7 showed, then run `shared_key_test "$NEW_VOLUME"`.

   Expect `cryptsetup exit status: 2`: cryptsetup refused the passphrase. If it prints 0, stop: the volume is not under the cell's own key. Roll the cell back, below, and find why before another move. Any other status, or a line that starts with `stop:`, proves nothing: fix its cause and run the step again.
10. Accept the cell as in step 5 of the move. Its governance status must match the first file, and recall must answer for an older note. One governed write must read back.
11. Remove both marks:

    ```bash
    kubectl annotate namespace "$NS" exomem.io/move-volume- exomem.io/move-storage-class-
    ```

12. Check the old volume's PV that step 3 recorded, the rollback copy until you destroy it. Expect its status `Released` and its reclaim policy `Retain`: `kubectl get persistentvolume "$OLD_PV"`.

13. Run the cell on the new volume for the soak. Its length is yours to set: cellctl has no timer for it. The old volume still opens with the shared passphrase until you destroy it.

Expected result: the cell serves from a new volume that only its own passphrase opens. Its old volume stays retained,
so `compliance` stays `unmet`. After you destroy the retained volume, `compliance` reads `unknown`, not `met`.
It stays `unmet` while the cell's node reports swap on or no core-dump control.
The volume key is one of several controls, and cellctl holds no proof of the others here. Keep the measured downtime and the
volume's size in your private migration record. Never commit them.

For the owner's cell, check the restart against cellctl's readiness deadline, as the move above describes.
If the move fails, follow "If the move fails" in the move above. Where it says to remove the mark, remove both marks (step 11).

### Accept the old volume's destruction

Run this only when the soak is over and the cell is accepted. It cannot be undone: the old volume and its data are gone,
so rollback is no longer possible.

1. Check that the cell serves from the new volume. The row's `volume_id` must be `$NEW_VOLUME`, not `$VOLUME`. If the shell of the move is gone, set the variables again from the row before the move is accepted: `VOLUME` is its `relocation_old_volume_id`, `NEW_VOLUME` its `volume_id`, `NS` is `exo-cell-<cell id>`, and `OLD_PV` comes from the command in step 3.
2. Delete the old volume at the provider:

   ```bash
   hcloud volume delete "$VOLUME"
   ```

   If the provider refuses because a server holds the volume, stop. After an accepted move the CSI driver has detached the old volume, so something still holds it. Detach it only when both checks hold:

   - Nothing on the server that holds it uses its device. Set `HOLDER_LOGIN` to your administrator login on the server that `hcloud volume describe "$VOLUME"` names, then list the volume's disk:

     ```bash
     ssh "$HOLDER_LOGIN" lsblk --output NAME,TYPE,MOUNTPOINTS "/dev/disk/by-id/scsi-0HC_Volume_$VOLUME"
     ```

     Expect only the disk's own line: no `crypt` child and no mount point.
   - No PV other than `$OLD_PV` names it: the command that set `OLD_PV` in step 3 prints only that name.

   Then run `hcloud volume detach "$VOLUME"` and the delete again. If either check fails, find what holds the volume. Do not detach it.
3. Check the provider no longer lists it: `hcloud volume describe "$VOLUME"`. Expect "not found".
4. Delete the retained PV object that you recorded in step 3: `kubectl delete persistentvolume "$OLD_PV"`.
5. Name the old volume to cellctl:

   ```bash
   kubectl annotate namespace "$NS" "exomem.io/move-accepted-volume=$VOLUME"
   ```

6. Read the row, as in step 6 above. Expect `retained` to list no entry for `$VOLUME`, `relocation_old_volume_id` empty and `relocation_accepted_at` set.
7. Remove the mark: `kubectl annotate namespace "$NS" exomem.io/move-accepted-volume-`.

cellctl removes an entry only when all of these hold:

- the mark names the volume exactly, and one entry has that ID;
- the entry's class is a Hetzner class;
- the cell serves from another volume;
- the provider reports the volume absent.

A mark that names another volume, or a volume that the provider still lists, changes nothing. An entry with no recorded
class stays, and so does the cell's `unmet` state. Report that entry; do not edit the row.

### Roll a moved cell back to the shared key

Until you destroy the old volume, the cell can go back to it. It then serves the old volume as it was when the move
stopped it: writes accepted since then are lost. Run this only when the moved cell cannot be accepted.

1. Follow [Roll a moved cell back](#roll-a-moved-cell-back). The old volume is a Hetzner volume, so `OLD_NODE` stays empty and nothing is uncordoned.
2. In its step 1, remove both marks: `kubectl annotate namespace "$NS" exomem.io/move-volume- exomem.io/move-storage-class-`.
3. Once the cell serves from the old volume, check that the row's `volume_id` is `$VOLUME`, not `$NEW_VOLUME`. Then delete the abandoned new volume and its PV. Use steps 2 to 4 of "Accept the old volume's destruction", with `$NEW_VOLUME` in place of `$VOLUME`, and `$NEW_PV` of the rollback in place of `$OLD_PV`.

cellctl does not record the abandoned new volume in `retained_volumes`, and it keeps the old volume's entry while the cell
serves from it. The row therefore reads `unmet` after a rollback, which is true: the cell is on the shared key again.
Never mark `exomem.io/move-accepted-volume` with the volume the cell serves from: cellctl ignores it.

## Remove the host

Move the host's cells off it first, and accept each one while its old volume
is still on the host as the rollback copy. Then run the removal playbook. The
playbook skips a cell already bound to another node. It moves a cell still on
the host itself, as a fallback: it waits until that cell serves, but you can
accept it only after the host is gone, with no rollback copy.

While the host is cordoned, a cell still on it cannot start again: an upgrade
or a re-render of that cell would leave it down. Pause cell upgrades for the
whole removal, and run no platform upgrade until step 6. The host must be
Ready, because the moves take their backups on it. If it is not, relocate its
cells as for a lost node first ([cloud-node-loss.md](cloud-node-loss.md)).

1. Follow [Pause cell upgrades](#pause-cell-upgrades) and keep its record for step 6.
2. Cordon the host: `kubectl cordon exomem-agent-dx1`.
3. List the cells whose live volume is on the host, with each volume's size:

   ```bash
   kubectl get pv -o json | jq -r --arg node exomem-agent-dx1 '.items[] | select(.status.phase == "Bound" and any(.spec.nodeAffinity.required.nodeSelectorTerms[]?.matchExpressions[]?; .key == "topology.topolvm.io/node" and (.values | index($node)))) | "\(.spec.capacity.storage) \(.spec.claimRef.namespace)"'
   ```

   Then check that the other nodes have room for them. Run the removal
   playbook's preflight alone, from a [checked checkout](cloud-platform-deploy.md#check-the-checkout).
   It moves and stops nothing, though it can load the WireGuard module on a
   node. It refuses as step 5 would, with the room each node has beyond the
   snapshot reserve:

   ```bash
   cd infra/ansible && ansible-playbook --inventory inventory.yml remove-agent.yml -e k3s_remove_node=exomem-agent-dx1 --tags preflight
   ```

   Expect the run to pass and to print `moving cells fit the remaining nodes' local pools`. If it refuses because the cells do not fit, add a node or free room first. For any other refusal, fix what it names, then run it again.
4. Move each listed cell, the largest first and one at a time, through [Move a cell to a new claim](#move-a-cell-to-a-new-claim). Accept each one (its step 5) before you move the next. If a cell cannot be accepted, roll it back ([Roll a moved cell back](#roll-a-moved-cell-back)), which uncordons the host, then stop the removal and do step 6.
5. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run the removal playbook, as in [cloud-node-pool.md](cloud-node-pool.md#remove-a-node):

   ```bash
   cd infra/ansible
   ansible-playbook --inventory inventory.yml remove-agent.yml -e k3s_remove_node=exomem-agent-dx1
   ```

   It refuses unless each cell still on the host fits one other general
   node's pool: the node's published free bytes must cover the cell's claim
   and still hold the snapshot reserve, twice the largest cell for each
   backup the node may run at once (32 GiB with 8 GiB cells and two backups).
   The refusal lists the room each node has beyond the reserve. A failed or
   timed-out move stops the playbook with the host still in the cluster and
   cordoned, and its message says what to do. Accept any cell the playbook
   moved itself, as in step 5 of the move.
6. Follow [Resume cell upgrades](#resume-cell-upgrades) using the saved record.
7. Destroy the cell array's LUKS header. Step 5 already closed the storage. This is irreversible, so type the confirmation yourself:

   ```bash
   ssh -t exomem-admin@100.64.0.40 'sudo cryptsetup erase /dev/md/exomem-cells'
   ```

8. Remove the host from the host list, regenerate the inventory, and run `site.yml` without `--limit` from a [checked checkout](cloud-platform-deploy.md#check-the-checkout).
9. Boot the server into the provider's rescue system.
10. If the disks are NVMe, wipe each whole disk: `nvme format --ses=1 /dev/nvme0n1`, then `/dev/nvme1n1`.
11. If they are not NVMe, wipe each whole disk with `blkdiscard -f /dev/<disk>`.
12. Remove the host's peer from NetBird.
13. In one reviewed commit, remove the host's passphrase entry from the secret matrix and from `infra/contracts/active-ansible-selection-v1.json`, and delete its SOPS files.

To stop the removal before step 5 ends, uncordon the host
(`kubectl uncordon exomem-agent-dx1`) and do step 6. A move that timed out
keeps its mark. Once that cell serves, from its old or its new volume, remove
the mark: `kubectl annotate namespace "$NS" exomem.io/move-volume-`.

Expected result: after step 8, every node has dropped the host's WireGuard
peer, inter-node rules and Tang rule. If it was the last WireGuard host, every
node has also stopped `wg-quick@wgexomem` and removed its configuration and
key. After step 10, `nvme format` has completed on both disks. The WireGuard
key, the agent token and the agent's kubelet client certificate were only on
those disks. Unless the wipe is confirmed,
[rotate the agent token](#rotate-the-agent-token), then
[the client CA](#rotate-the-client-ca): `blkdiscard` and an empty
`blkid --probe` do not prove erasure.


## Rotate the server token and etcd upload key

`infra/scripts/rotate_k3s_credentials.py` rotates the K3s server token and the
etcd snapshot upload key together, as steps 06 to 21 of one procedure. It does
not rotate the agent token: use [Rotate the agent token](#rotate-the-agent-token)
for that. It does not rotate a CA either.

The operator runs it outside any agent session, and only after the whole
credential-custody programme has landed. Another programme owns that work. It
has four parts:

- root SSH leaves agent enrolment;
- the SOPS age identity moves to operator-only custody;
- the HCP Terraform state of the durability root becomes operator-only, because
  step 12 escrows the new upload key from that state's outputs;
- decrypts run where agents cannot reach.

Until all four land, a rotation leaves the new values readable by an agent with
production access. Agents run as the operator's own OS user, so the places this
procedure uses are agent-reachable until then too: the work directory
`/run/user/$UID/k3s-rotation` holds the saved Terraform plan and step 15's
plaintext variables, and step 4 puts `TF_TOKEN_app_terraform_io` in the
operator's shell. The custody programme names where they move.

The script prints one content-free line per step: its outcome, counts, HTTP
codes and Terraform's plan summary, never a value. It keeps its non-secret step
state on disk in `--state-dir`, and the saved Terraform plan and other secret
temporaries only in the tmpfs `--work-dir`. A rerun with the same arguments
skips completed steps.

### Arguments

The subcommands are `run` (every step not yet done), `step <id>` (one step) and
`status` (which steps are done; takes `--version` and `--previous-version`, or
`--state-dir`). `run` and `step` take:

- `--version`: the new version, for example `v3`. Every target ciphertext of
  this version must be new.
- `--previous-version`: the version the server runs now. Step 17 probes the
  read-only `/v1-k3s/encrypt/status` route, which needs the server role, and
  expects 401 for it.
- `--server`: the server's NetBird address.
- `--since`: an RFC 3339 time from before the leak or the last trusted
  snapshot. Step 20 checks every snapshot object written since.
- `--work-dir`: a tmpfs or ramfs directory, for example
  `/run/user/$UID/k3s-rotation`. The script refuses any other filesystem.
- `--state-dir`: where the step state lives across reboots. The default is
  `${XDG_STATE_HOME:-~/.local/state}/exomem/k3s-credential-rotation/<previous>-to-<version>`,
  for example `.../v2-to-v3`, so each rotation keeps its own record. Keep it
  after the rotation: a later restore reads step 14's time from it, and the
  next rotation writes a directory of its own.
- `--age-recipient`: an age public key that the new ciphertexts are sealed to.
  Repeat it for each recipient. The script needs at least one, prints them all
  before the first step, and ignores `SOPS_AGE_RECIPIENTS` in its environment.
- `--node-command`: the transport to the server as a JSON argv list. The
  default is `["ssh", "-T", "exomem-admin@<server>", "sudo"]`. The rehearsal
  passes its container command.
- `--escrow-source`: `sops` (the default) reads values from
  `infra/secrets/escrow/`. `plain-dir:PATH` is for the rehearsal only.
- `--restore-key-version`: the escrowed restore key version for steps 19 and 20.
  The default is `v1`.
- `--group-vars`: the group variables that give the S3 endpoint, region and
  bucket. The default is `infra/ansible/group_vars/hosted_nodes.yml`.
- `--repo-root`: the worktree. The default is the script's own checkout.

### Procedure

1. Search the incident transcripts for reads of the server's CA material, by
   path only: `grep -c -E '/var/lib/rancher/k3s/server/(tls|cred|db)' <transcripts>`.
   Expect 0.
2. List who reaches port 6443 over NetBird. The server token alone fetches the
   bootstrap data, CA keys and secrets-encryption key included, from
   `/v1-k3s/server-bootstrap`. If step 1 found a read, or the token reached
   anyone who can also reach 6443, stop. Rotate the client CA and run
   `k3s secrets-encrypt rotate-keys` as separate work first.
3. Create a worktree from `origin/main`, and run
   [Check the checkout](cloud-platform-deploy.md#check-the-checkout) in it.
4. Set `SOPS_AGE_KEY_FILE`, `TF_CLOUD_ORGANIZATION` and
   `TF_TOKEN_app_terraform_io` in your shell. Until custody lands, an agent
   session of your OS user can read them there.
5. Start the rotation:

   ```bash
   infra/scripts/rotate_k3s_credentials.py run --version v3 --previous-version v2 \
     --server <server> --since <RFC 3339 time> --work-dir "/run/user/$UID/k3s-rotation" \
     --age-recipient <operator age public key>
   ```

   Check that the `recipients:` line names exactly the operator-only
   recipients. If it does not, press Ctrl-C before step 06 ends.
6. Wait for the run to stop after `step 13-select-version: done`. Steps 06 to
   12 take the pre-rotation snapshot, escrow the new server token, wait for an
   upload, plan and apply the upload-key replacement, and escrow the new key.
   Step 10 refuses any plan other than `Plan: 1 to add, 0 to change, 1 to destroy.`
7. Update the B2 key watcher's pinned set as in
   [cloud-key-custody.md](cloud-key-custody.md). In your copy of the pinned
   set, replace the old upload key's ID with the new one. Then run
   `gh secret set KEY_WATCHER_PINNED_SET --env key-watcher < <your file>` and
   `gh workflow run b2-key-watcher.yml`.
8. Push the branch that step 13 committed, and open the selection pull request.
   Get it reviewed, but do not merge it yet.
9. Freeze production convergence. From now until the merge in step 11, no
   session runs `site.yml` or a gate. The freeze is text only.
10. Run the same command as in step 5 again. Steps 14 to 17 rotate the running
    server token, converge the fleet, save the bootstrap data again, restart
    the server and probe both tokens on `/v1-k3s/encrypt/status`, which needs
    the server role. Step 17 expects 401 for the previous version and 200 for
    the new one.
11. As soon as `step 17-probe-tokens: done` prints, merge the selection pull
    request. Nothing after step 17 can undo the rotation.
12. Let the run finish steps 18 to 21: a post-rotation snapshot, the bucket
    check, the tamper check and the next scheduled upload. Step 21 waits for
    the next scheduled snapshot, up to 30 minutes.
13. Run the governed gate of
    [Converge the fleet](cloud-platform-deploy.md#converge-the-fleet) twice. The freeze ended with the merge in step 11.
    Expect the second pass to report no change.
14. Ask the operator for an explicit go to delete the pre-rotation snapshots.
    This cannot be undone.
15. With that go, delete the pre-rotation snapshot objects in the B2 console.
    No etcd key has `deleteFiles`.
16. Delete the local `pre-credential-rotation` snapshot on the server.
17. Keep the previous version's escrow only while an S3 snapshot still needs
    it.

If a step fails, the script prints `failed` or `refused` and the next action.
For step 14 to 16 failures (wrong token, `newer than datastore`, a re-save that
refuses), follow the failure branches of
[Rotate the agent token](#rotate-the-agent-token), with the server token's
escrow files.

After a reboot or a lost session, run the same command again. The state
directory survives the reboot, so the run continues at the first step that is
not done. A ciphertext that this rotation already wrote, with the digest the
state file records, is kept as it is, and no new value is generated. A Terraform
plan lost with the tmpfs makes step 11 refuse once. The next run plans again.

Expected result: the run ends with `step 21-scheduled-upload: done`, and the
governed gate's second pass reports no change. The key watcher reports
`0 active`. On `/v1-k3s/encrypt/status`, which needs the server role, the old
token gets 401 and the new one 200.

## Rotate the agent token

Rotate `k3s_agent_token` when a disk that held it leaves your custody unwiped.
`k3s token rotate` cannot do it: K3s leaves the agent token alone while
`agent-token` is configured. The rotation changes the configured token and
restarts the server.

That restart leaves etcd with the old copy of `server/cred/passwd`, because
K3s saves its bootstrap data at start only when etcd holds none. The server's
next start would then stop with `cred/passwd newer than datastore`. Step 4 saves
the data again. The `Cloud k3s-link rehearsal` workflow rehearses the K3s side of these steps
on a disposable cluster.

1. Escrow the next version, here v2, to both destinations. Keep v1 for the undo:

   ```bash
   openssl rand -base64 48 | infra/scripts/secret_handoff.py \
     --matrix "$matrix" --repository-root "$repo_root" \
     --secret k3s_agent_token --version v2 \
     --destination ansible.hosted-node.k3s-agent-token.active \
     --destination escrow.k3s-agent-token.active --source stdin
   ```

2. In a reviewed commit, set `ansible.hosted-node.k3s-agent-token.active` to `v2` in `infra/contracts/active-ansible-selection-v1.json`.
3. From a [checked checkout](cloud-platform-deploy.md#check-the-checkout), run `site.yml` as in [Add the host](#add-the-host). The server restarts with v2, then each agent restarts with it.
4. Save the bootstrap data again on the server. Do not replace the helper with a typed `k3s token rotate`: an empty or wrong `--new-token` rotates the server token. Run `ssh exomem-admin@<server> 'sudo /usr/local/sbin/exomem-k3s-resave-bootstrap'`.
5. Restart the server: `ssh exomem-admin@<server> 'sudo systemctl restart k3s && sudo k3s kubectl get --raw=/readyz'`.
6. Present the old credential, then the new token, each alone, to the server. Each travels from SOPS over SSH, and `curl` reads it from stdin. Set `escrow` to each escrow file in turn, and run the command:
   - for a rotation from v1 to v2, the old credential is `infra/secrets/escrow/k3s-agent-token.v1.sops.json`, and the new token is `k3s-agent-token.v2.sops.json`;
   - for the first selection of an agent token, the old credential is the selected server token's escrow file, for example `k3s-server-token.v1.sops.json`, because agents used the server token until an agent token was set. The new token is `k3s-agent-token.v1.sops.json`.

   ```bash
   escrow=infra/secrets/escrow/k3s-agent-token.v2.sops.json
   sops decrypt --extract '["token"]' "$escrow" \
     | ssh exomem-admin@<server> 'read -r token; printf "user = \"node:%s\"\n" "$token" \
       | sudo curl -sS -o /dev/null -w "%{http_code}\n" -K - \
         --cacert /var/lib/rancher/k3s/server/tls/server-ca.crt https://127.0.0.1:6443/v1-k3s/readyz'
   ```

Expected result: step 4 prints `bootstrap data saved again; the server token is
unchanged`. Step 5 prints `ok`, and `kubectl get nodes` shows every node Ready.
Step 6 prints `401` for the old credential and `200` for the new token. Repeat
it if it prints `503`, which means the server is still starting. A Ready agent
does not prove the new token, because a joined agent also authenticates with
its kubelet client certificate.

If step 4 reports that the server token changed, do not restart K3s. With the
old token in its configuration, the server would no longer find its bootstrap
data in etcd. While the server runs, rotate the token back to the selected escrowed
server token, then run step 4 again:

```bash
sops decrypt --extract '["token"]' infra/secrets/escrow/k3s-server-token.v2.sops.json \
  | ssh exomem-admin@<server> "sudo sh -c 'read -r t; test -n \"\$t\" && exec k3s token rotate --new-token \"\$t\"'"
```

The token reaches the root shell on stdin, so sudo logs only the script text.

If step 4 reports that `k3s token rotate` failed and the token is unchanged,
run step 4 again.

If the server stops with `newer than datastore` before step 4, remove the file
it names: `sudo rm /var/lib/rancher/k3s/server/cred/passwd`. Then run
`sudo systemctl restart k3s`, and continue with step 4.

To undo, select v1 again in a reviewed commit and repeat steps 3 to 6, with the
expected codes swapped.

### What a lost disk still exposes

The agent-token rotation closes the token, not the other credentials on the
disk. The disk also held the agent's kubelet client certificate and key, under
`/var/lib/rancher/k3s/agent/`, and its node password,
`/etc/rancher/node/password`. K3s keeps accepting that certificate after the
token rotation. With it, a caller can act as that node in the API server, and
get new kube-proxy and k3s-controller client certificates from the server.
While the host's Node still exists, the certificate and the node password also
get a new kubelet client certificate.

Expiry is therefore no remedy: until a removed host's certificate expires, it
can get other new certificates, and a host still in the cluster renews its
own. [Rotate the client CA](#rotate-the-client-ca) after the token to close
this exposure. K3s checks the node password only after a valid token or
certificate, so the password alone gets nothing once both are rotated. Do not
delete a node-password Secret by hand. K3s deletes it with its Node, and
creates it again from the next password that a valid credential presents. The
host firewall's rules admit port 6443 from the private network only for the
other inventoried nodes' addresses. This limits who outside the cluster can
use these credentials.

After both rotations, the disk still holds the agent's kubelet serving
certificate and key. The server CA signed them, and they stay valid until the
certificate expires, at most a year after K3s issued it. Before the rotation,
a holder of the disk's certificate and node password could also get a serving
certificate on their own key. It can name any addresses, and stays valid for a
year from then. Deleting `serving-kubelet.key` revokes neither certificate.
They help only someone who can intercept the API server's traffic to a
kubelet, who could then answer as that host's kubelet.

## Rotate the client CA

Rotate the cluster's client CA when a disk that held an agent's kubelet client
certificate leaves your custody unwiped. That is a failed disk the provider
swapped, or the disks of a removed host whose wipe is not confirmed. Rotate the
agent token first. Afterwards the cluster refuses every client certificate the
old client CA signed, the disk's among them.

The k3s role installs the helper `exomem-k3s-rotate-client-ca` on the server.
It generates a new client CA there and loads it with
`k3s certificate rotate-ca --force`. Without `--force`, K3s accepts a new CA
only if it chains to the current one, so that certificates from both stay
trusted. This rotation must end that trust, so the helper makes an unrelated
CA. `--force` skips K3s's own checks, so the helper first checks that the new
key matches its certificate. The new key never leaves the server. K3s keeps it in
its datastore, encrypted with the escrowed server token, as it keeps the client
CA it replaces. The `Cloud k3s-link rehearsal` workflow rehearses steps 3 to 7
on a disposable cluster. In place of the probe certificate, it
presents a copy of the agent's kubelet client certificate before and after.

Only the client CA changes. The join token's CA hash, the agent token,
ServiceAccount tokens and the CA that pods trust stay the same. These change:

- From the server's restart until an agent restarts, the API server refuses
  that agent's kubelet. Kubernetes marks a refused agent NotReady after about a
  minute, and cellctl then publishes no cell slots for it. `kubectl logs` and
  `kubectl exec` fail for the agent's pods until it restarts.
- A NotReady agent's pods go NotReady too, which interrupts the traffic to its
  cells. Under the default tolerations, Kubernetes evicts them after 300 s, and
  an evicted cell restarts when its agent is back. cellctl does not relocate a
  cell because its node is NotReady.
- K3s rewrites the admin kubeconfig, `/etc/rancher/k3s/k3s.yaml`, when the
  server restarts. A copy taken before the rotation is refused.
- Every client certificate, break-glass included, is refused from step 4.
  The routine reader's token is not a certificate and keeps working.
- An etcd snapshot taken before the rotation holds the old client CA. A
  restore from one brings the old client CA back: follow the warning in
  [Restore etcd from an older snapshot](cloud-node-loss.md#restore-etcd-from-an-older-snapshot).

Step 5 gives new client keys to a host whose disk left custody and that stays
in the cluster. That disk held its current keys.

Preconditions:

- The agent token is rotated, and step 6 of
  [Rotate the agent token](#rotate-the-agent-token) printed `401` for the old
  token. Otherwise the disk's token gets certificates from the new client CA.
- Every node is Ready, and `ansible k3s_agents -m ansible.builtin.ping`, run in
  `infra/ansible`, reaches every agent.

Steps:

1. On the server as root, issue a one-hour probe certificate from the old client CA. It has no group and no binding, so it can only ask who it is. Expect `exomem-client-ca-probe` and its `notAfter`; finish step 8 before that time, or an expired probe passes step 8 for the wrong reason:

   ```bash
   (
   set -euo pipefail
   umask 077
   admin() { k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "$@"; }
   probe=/root/.kube/client-ca-probe.kubeconfig
   work=$(mktemp -d)
   trap 'rm -rf -- "$work"' EXIT
   openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$work/key.pem"
   openssl req -new -key "$work/key.pem" -subj "/CN=exomem-client-ca-probe" -out "$work/csr.pem"
   csr="exomem-client-ca-probe-$(date -u +%Y%m%dt%H%M%S)"
   admin apply -f - <<EOF
   apiVersion: certificates.k8s.io/v1
   kind: CertificateSigningRequest
   metadata:
     name: ${csr}
   spec:
     request: $(base64 -w0 < "$work/csr.pem")
     signerName: kubernetes.io/kube-apiserver-client
     expirationSeconds: 3600
     usages: [digital signature, client auth]
   EOF
   admin certificate approve "$csr"
   for _ in $(seq 30); do
     certificate=$(admin get csr "$csr" -o jsonpath='{.status.certificate}')
     [ -n "$certificate" ] && break
     sleep 1
   done
   test -n "$certificate"
   printf '%s' "$certificate" | base64 -d > "$work/cert.pem"
   openssl x509 -in "$work/cert.pem" -noout -enddate
   admin config view --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d > "$work/ca.pem"
   k3s kubectl --kubeconfig "$probe" config set-cluster evermatter --server="$(admin config view --raw -o jsonpath='{.clusters[0].cluster.server}')" --certificate-authority="$work/ca.pem" --embed-certs=true >/dev/null
   k3s kubectl --kubeconfig "$probe" config set-credentials probe --client-certificate="$work/cert.pem" --client-key="$work/key.pem" --embed-certs=true >/dev/null
   k3s kubectl --kubeconfig "$probe" config set-context probe --cluster=evermatter --user=probe >/dev/null
   k3s kubectl --kubeconfig "$probe" config use-context probe >/dev/null
   k3s kubectl --kubeconfig "$probe" auth whoami -o jsonpath='{.status.userInfo.username}'; echo
   )
   ```

2. Take an etcd snapshot now, and record the name it prints: `ssh exomem-admin@<server> 'sudo /usr/local/sbin/exomem-k3s-etcd-snapshot save --name pre-client-ca-rotation'`. Use the helper rather than `k3s etcd-snapshot` directly: the shell command sends its own S3 credentials, and the helper loads the root-only environment file first.
3. Load a new client CA on the server, and record the directory it prints: `ssh exomem-admin@<server> 'sudo /usr/local/sbin/exomem-k3s-rotate-client-ca'`.

After step 3 succeeds, continue to step 4; to back out, undo after step 7.
Step 3 changes only K3s's datastore. Any start of K3s on the server loads the
new client CA, a reboot or an upgrade included. Until then, the undo refuses,
because the old pair is still the one on disk.

Steps 4 to 6 restart K3s. From the server's restart until an agent restarts,
the API server refuses that agent's kubelet. Do steps 4 to 6 without a pause.

4. Restart the server: `ssh exomem-admin@<server> 'sudo systemctl restart k3s && sudo k3s kubectl get --raw=/readyz'`.
5. If the host whose disk left custody stays in the cluster, remove its agent's client keys: `ssh exomem-admin@<host> 'sudo sh -c "rm -f /var/lib/rancher/k3s/agent/client-*.key"'`.
6. Restart K3s on every agent at once: `cd infra/ansible && ansible k3s_agents --forks 20 -m ansible.builtin.systemd_service -a 'name=k3s-agent state=restarted'`.
7. Check that every node is Ready, with the admin kubeconfig on the server: `ssh exomem-admin@<server> 'sudo k3s kubectl get nodes'`.

8. Present the probe certificate again: `ssh exomem-admin@<server> 'sudo k3s kubectl --kubeconfig /root/.kube/client-ca-probe.kubeconfig auth whoami'`. Then delete it: `ssh exomem-admin@<server> 'sudo rm -f /root/.kube/client-ca-probe.kubeconfig'`.
9. When you accept the rotation, delete the directory that step 3 printed, which holds the old client CA's key, and the local copy of the step 2 snapshot, which scheduled pruning never removes: `ssh exomem-admin@<server> 'sudo rm -rf <directory> && sudo rm -f /var/lib/rancher/k3s/server/db/snapshots/<name>'`. Check that `<name>` is the full name step 2 printed: the second command removes one file only.

Expected result: step 1 prints `exomem-client-ca-probe`. Step 2 logs `Snapshot <name> saved.`
twice with the same name: once for the local copy and once for the S3 copy. One
line means the S3 upload failed and only the local copy exists. Step 3 prints the SHA-256 fingerprints of the old and
the new client CA, and the directory that keeps the old pair. Step 4 prints
`ok`, and step 7 shows every node Ready within a few minutes. Step 8 prints
`error: You must be logged in to the server (Unauthorized)`: the API server
refuses that certificate, as it now refuses the lost disk's. A node that stays
NotReady still runs on certificates from the old client CA: restart K3s on it.

If step 3 refuses or fails, the cluster keeps its client CA. Remove the cause
it prints, and run step 3 again.

If the server does not start in step 4, read its log:
`sudo journalctl -u k3s`. If K3s cannot start on the new client CA, restore
etcd from the snapshot of step 2, as in
[cloud-node-loss.md](cloud-node-loss.md#restore-etcd-from-an-older-snapshot).
Set `SNAPSHOT` to the name that step 2 printed. If step 2 printed its line only
once, restore the local copy instead. The server's `config.yaml` turns S3 on, so
switch it off on the command line, on the stopped server:
`sudo k3s server --cluster-reset --etcd-s3=false --cluster-reset-restore-path=/var/lib/rancher/k3s/server/db/snapshots/<name>`.
The other steps of that procedure still apply.
The restore brings back the old client CA and loses only what changed after
step 2. The agents have not
restarted yet, so they still hold certificates from the old client CA.

To undo the rotation after step 7, load the old pair again, then repeat steps
4 to 7. The cluster then accepts the old client CA's certificates again, the
lost disk's among them:

```bash
ssh exomem-admin@<server> 'sudo /usr/local/sbin/exomem-k3s-rotate-client-ca --restore <directory>'
```
