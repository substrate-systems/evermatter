## Context

The edge terminates public TLS on the server node and forwards to the gateway over plain HTTP. The gateway forwards to a cell over plain HTTP at the cell's Service (`defaultCellOrigin` in the control plane's `cloud-handler.ts`). Other pod hops are plain HTTP too:
- `cellctl` to a cell's health and traffic ports;
- memory-health to its synthetic cell;
- a cell to its artifact broker, media edge and slot lease.

The cell runtime has no egress. Cell Jobs reach object storage over TLS.

The gateway, `cellctl`, the key custodian and the edge are all pinned to the server node (`infra/helm/platform/values.yaml`). A hop crosses a wire only when a cell runs on an agent. Flannel carries that traffic as VXLAN on the node's private interface. The private interface is one of three links:
- the provider's Cloud network;
- a dedicated server's vSwitch VLAN;
- for a host outside the provider's network, the `wgexomem` WireGuard link (`k3s_private_link: wireguard`).

Only the last is encrypted.

Facts this design rests on, from primary sources for the pinned K3s v1.35:
- `flannel-backend` is a server option and must be identical on every server. `flannel-conf` is an agent option, which each node reads from its own file (K3s `pkg/cli/cmds/agent.go`). Every node, agents included, needs the WireGuard kernel module (K3s networking options).
- When `flannel-conf` names a file, K3s uses it as is and ignores `flannel-backend` (`ConfOverride` in K3s `pkg/agent/flannel/setup.go`). The role already renders that file whenever `k3s_flannel_mtu` is set.
- Flannel's WireGuard backend has `Type: wireguard`. It listens on UDP 51820 by default (`ListenPort`), creates the interface `flannel-wg`, and subtracts a fixed 80-byte overhead from the MTU (flannel `pkg/backend/wireguard`). K3s's own generated configuration sets `PersistentKeepaliveInterval: 25`.
- K3s documents no procedure to switch a running cluster from VXLAN to WireGuard. An earlier K3s migration (legacy WireGuard to `wireguard-native`) updated every server and rebooted all nodes, servers first, with a short outage.

## Goals / Non-Goals

**Goals**
- All pod traffic between nodes is encrypted and authenticated, whatever the underlying link.
- A node converged from a checkout at or after the switch commit cannot fall back to VXLAN or join without WireGuard. A run from a checkout at or after the MTU rollout commit stops before it changes the backend, unless it passes the window flag. An older checkout carries no guard and can rewrite every node's firewall, so the runbooks run only from current `main` or from a commit that a procedure selects on purpose. Two guards in the role's `tasks/flannel_backend.yml`, which every checkout from the MTU rollout commit on carries, enforce this. One refuses to change the backend that a node runs unless the switch or rollback window passes its flag. The other refuses to drop a certificate cap that the server runs.
- The switch and its rollback are rehearsed before production, and production switches once, in a planned window.

**Non-Goals**
- TLS between the gateway and a cell (D2).
- Host-network traffic. The kubelet port, the API server and disk unlock (Tang) do not use flannel. They keep their own TLS or Tang's protocol, and the security model says so.
- Protection from root on a node, which can read a cell's memory and volume directly. `make-cloud-cells-operator-resistant` owns that boundary.

## Decisions

### D1. Flannel's `wireguard-native` backend carries all pod traffic between nodes

The role gains `k3s_flannel_backend`, with `vxlan` as the default and `wireguard-native` as the target. With `wireguard-native`, the role always renders the flannel configuration file, because the file is the only place to set the port (D3), and it overrides the K3s flag anyway. The file sets these fields:
- `Backend.Type: wireguard`;
- `ListenPort` from `k3s_flannel_wireguard_port` (D3);
- `PersistentKeepaliveInterval: 25`;
- `MTU` from `k3s_flannel_mtu`, the role's one MTU input, which it already bounds by the smallest link in use.

With `wireguard-native`, the role requires `k3s_flannel_mtu` and renders the file on every node, servers and agents. It also sets `flannel-backend: wireguard-native` on servers, so an agent without the file still runs WireGuard and not VXLAN. An assert refuses any backend value other than `vxlan` and `wireguard-native`. It prevents a typo from leaving a node on K3s's default VXLAN, in plaintext, with no error. It fires wrongly only if K3s adds a backend this change does not use.

One backend applies to the whole cluster, because flannel runs one backend per cluster. Mixed backends are not a supported state and are never planned.

A preflight task refuses to configure K3s on a node where the WireGuard module cannot load, so a node without it never joins.

### D2. No TLS from the gateway to a cell

A reader may expect HTTPS on this hop, so the choice is recorded here.

- **Across nodes**, D1 encrypts and authenticates every packet between the two nodes' WireGuard keys.
- **On one node**, the packet goes from one pod's network namespace to another through the node's kernel bridge. It never reaches a wire. Only node root could capture it, and node root can read the cell's mounted volume and memory directly.
- **Authenticating the cell** is already covered by other controls:
  - the cell namespace's default-deny NetworkPolicy, which admits only gateway pods to the cell port;
  - the gateway's NetworkPolicy, which limits its egress to cell pods on that port;
  - `contain-cloud-controller-compromise`, whose pinned trust anchors (D2) and closed pod template (D3) stop the controller from planting a fake cell.

Per-cell TLS would add a certificate authority to run. Its signing key would have to sit outside `cellctl`'s reach, or a compromised controller could mint a certificate for a fake cell. It would also add issuance and rotation for every cell, plus a trust anchor for the gateway to pin. None of that adds protection against anyone short of node root. The operator chose WireGuard between servers without TLS to cells on 2026-11-22.

Revisit D2 if any pod hop starts to leave the cluster's nodes, or if a hop starts to cross a network that WireGuard does not cover.

Per-cell TLS would also protect a cell's traffic from root on another node, which can redirect pod traffic (Risks). VXLAN has the same exposure today, and root on a node is admin-tier under the operator-resistance design. This change records that exposure as a limit; it does not close it.

### D3. Port and MTU

- **Port.** `k3s_flannel_wireguard_port` defaults to 51830. Flannel's default 51820 is already `k3s_wireguard_port`, the private-link WireGuard on hosts outside the provider's network. 51821 is flannel's IPv6 default. The firewall admits the flannel port from every other cluster node on the private interface. With `wireguard-native`, the role deletes the VXLAN 8472 rule, so a stray VXLAN packet between nodes is dropped.
- **MTU.** The WireGuard backend's `MTU` is `k3s_flannel_mtu`, which the role bounds by `k3s_smallest_link_mtu`. Flannel subtracts its fixed 80 bytes, so pods run at that MTU minus 80. For example, with `k3s_flannel_mtu` at 1400, the smallest dedicated link, pods run at 1320. That already accounts for the outer WireGuard, because the link MTU is the outer interface's MTU. `k3s_flannel_pod_mtu` follows the backend: minus 50 for VXLAN, minus 80 for WireGuard. Today's rule stays in force: a wrong MTU drops large packets silently, so the rehearsal probes it (D5).

### D4. Rollout: one reviewed commit, in a window, server first

The role's default was `vxlan` until the switch commit, which sets `wireguard-native`. Before that commit a routine platform run never restarted a production server, which is the lesson from the flannel MTU rollout (`docs/runbooks/cloud-dedicated-host.md`). A cluster switches through one reviewed commit that sets `k3s_flannel_backend: wireguard-native`, and only while it has one server and no agent. The runbook's second step, after the freeze, checks that and stops if an agent exists. The commit runs in an operator window:
1. Merge the commit, then converge the server. The role's handler stops K3s, deletes `flannel.1` and `flannel-wg`, and starts K3s, so no route of the old device survives.
2. Check the outcome checks in the runbook.

The signing cap of `make-cloud-cells-operator-resistant` (task 4.8) also restarts the server. As that change decided, the operator's inventory sets it, `k3s_cluster_signing_duration: 1h`, in this window, so production pays for one restart. The runbook copies the maintained inventory variables into the selected checkout and checks the server's configuration for the cap afterwards. A role guard keeps a later run from dropping it: while the server's configuration carries the cap, a run whose variables lack it stops before it changes anything.

Before the window, the gate converges the fleet at current `main`, and the window stops if a path that the run reads changed since (`infra/ansible`, `infra/contracts`, `infra/scripts` and the platform chart's seccomp profile). The switch run then changes only the backend and the cap, and a failure points at the switch or the certificate cap.

With one server and no agent, only that server restarts and no pod traffic crosses a wire during the switch. That is the cheapest time to switch, and it is the only case this change supports. If a later run has reverted the backend, because it passed the window flag or carried no guard, the runbook restores it with agents joined. That is a whole-fleet run from current `main` with the window flag, under the window's freeze, and pod traffic between the server and each agent stops until that agent's turn ends. Nothing in the role stops an agent from joining on VXLAN before the window; if one does, the runbook stops at its second step, and that cluster needs its own reviewed procedure. After the switch the default is `wireguard-native`, so a later agent joins with it. That first join under WireGuard has not been rehearsed: the rehearsal switches an agent that has already joined, and the live role test runs on VXLAN. The role can run another command in place of `modprobe` (`k3s_flannel_wireguard_modprobe`), but a rig under WireGuard still needs the module loaded on its host, and this change does not build that. Task 2.2 is the first proof of that join. A failed join sends nothing in clear, because the new agent renders the WireGuard configuration from its first start and never runs VXLAN. Its pods are unreachable until the operator removes it. The runbook's join checks (backend annotation, the server's WireGuard peer and handshake, a cross-node probe) find a failed join, and removing the agent is the remedy; the rollback below is the last resort, because it moves the whole cluster back to VXLAN in clear.

The switch restarts no workload. A pod that started before the switch keeps its MTU until it next starts, cell pods included, which cellctl recreates on its own schedule. A pod older than the MTU rollout runs at the MTU flannel took from its interface then, for example 1400 on a 1450-byte interface; a pod from between the two windows runs at 1350. Its traffic with a pod started on WireGuard at 1320 still crosses: TCP settles on the smaller of the two ends' MTUs, and a don't-fragment packet at the WireGuard pod MTU fits the path. The rehearsal proves this for the 1350 and 1320 pair only (check 14); an older, larger MTU rests on the same TCP rule and is not rehearsed. Restarting the platform's workloads instead would interrupt the single-replica ingress and still leave the cells at their old MTU.

**Rollback.** The rollback PR is opened, reviewed and green before the window, and merged only when needed. The repository merges by squash only, so the PR is one commit stacked on the switch PR's final head and retargeted to `main` after the switch merges. Right after that merge, the operator rebases it onto `main`, so its CI runs during the window's checks. A failed switch waits for that CI run and the merge. The PR stays a draft until a rollback needs it, so that nobody merges it by mistake. The operator marks it ready only once it targets `main`. A new reviewed commit sets `k3s_flannel_backend` back to `vxlan` and keeps `k3s_flannel_mtu` and any signing cap. It is not a revert of the switch commit, which also carries runbook, rehearsal and task changes. The role then renders the same file with `Type: vxlan`, which its validation accepts. One run converges every node, server first, and deletes `flannel-wg`. No workload restarts: a pod started on WireGuard has the smaller MTU, which fits the VXLAN path. A role test runs this change of value, and the rehearsal (D5) runs the rollback as well as the switch. After a rollback, the operator corrects the security model and the privacy page.

### D5. Rehearsal

The disposable K3s link job (`.github/workflows/cloud-k3s-link.yml`, `infra/cloud-rehearsal`) already runs a server and an agent for the MTU, token and client-CA rotations. It gains these steps:
1. Start on VXLAN, then switch to `wireguard-native` with the role handler's steps, server first, with the agent already joined. Check pod-to-pod traffic between the two nodes. The live runbook switches only a single server, and the rehearsal does not cover a fresh join under WireGuard.
2. Capture on the link during a cross-node HTTP request. Check that the capture holds only host-network traffic (API server 6443, kubelet 10250) and UDP to the flannel WireGuard port, with no 8472 and no plaintext HTTP.
3. Send don't-fragment probes at the pod MTU over a WireGuard underlay between the two nodes, to reproduce a `wgexomem` host. A probe one byte larger must fail.
4. Roll back to VXLAN without recreating the pods, and repeat step 1.

The job's nodes share one kernel. Restarting a node's container would recreate its network namespace, so the rehearsal restarts K3s in place, keeping the namespace, and can delete `flannel.1` or `flannel-wg` and keep pods at an old MTU. The shared kernel reproduces the WireGuard underlay for the MTU probe (README check 16). No two-host run is needed.

## Risks / Trade-offs

- **A short outage in the window.** Pod networking restarts. Mitigation: switch while the cluster has one server, rehearse the steps, and announce the window through the fleet's maintenance procedure.
- **CPU cost.** WireGuard encrypts in the kernel, and at cell traffic rates the cost is small. The rehearsal records the before and after request latency between nodes.
- **Authentication covers the link, not another node's root.** Flannel reads each node's WireGuard key and endpoint from Node annotations. The K3s controller credential, present on every node, can patch any Node's status. Root on one node can therefore redirect another node's pod traffic to itself. VXLAN has the same exposure. The security model states that the claim protects pod traffic on the link, not against root on a cluster node.
- **No documented switch procedure upstream.** Mitigation: on the pinned K3s version, the rehearsal runs the role handler's steps by hand, not the full role, including rollback, with the network namespace kept across restarts (D5).
- **The full role has not run with `wireguard-native` on live nodes.** The live role test pins `vxlan`: its rig needs the WireGuard module loaded on the host that runs its containers. The role's contract tests cover the rendered files and the firewall rules. The first agent join's checks in the runbook are the first proof of the full role under WireGuard. This change does not build a rig for it.

## Migration Plan

1. Merge the role, rehearsal and runbook with the default `vxlan`. No production effect.
2. In an operator window, merge and run the commit that sets `wireguard-native`. Verify in the window.
3. Update `docs/cloud-security-model.md` from the live configuration checks and the rehearsal's capture. The privacy copy may then state that pod traffic between servers is encrypted, and that traffic within one server never leaves it.
4. When the first agent joins, capture a cross-node request live and record it.

## Open Questions

None.
