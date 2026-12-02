## 1. Source and rehearsal

- [x] 1.1 In the `k3s` role, add `k3s_flannel_backend` (default `vxlan`) and `k3s_flannel_wireguard_port` (default 51830). With `wireguard-native`, render the flannel configuration file with `Type: wireguard`, the port, `PersistentKeepaliveInterval: 25` and `MTU` from `k3s_flannel_mtu`, which `wireguard-native` requires. Derive `k3s_flannel_pod_mtu` from the backend's overhead (50 or 80). Admit the WireGuard port from the other cluster nodes and delete the 8472 rule. Refuse to configure K3s on a node where the WireGuard module cannot load. Render the flannel file on every node, set `flannel-backend` on servers, and assert the backend value. Update the agent join assert that requires 8472 on every peer (`agent.yml`), and the flannel handlers and drift check that read `flannel.1`. Evidence: rendered-template tests for both backends, including a `wgexomem` host, a refused port equal to `k3s_wireguard_port`, a refused unknown backend value, and a role run that reverts `wireguard-native` to `vxlan` with the file installed and passes validation.
- [x] 1.2 Extend the K3s link rehearsal with the switch, the capture, the don't-fragment MTU probe over a WireGuard underlay and the rollback, with the network namespace kept across K3s restarts or those steps on a two-host run (design D5). Evidence: the CI run, with the capture summary and the probe sizes.
- [x] 1.3 Add the switch window and the rollback to the runbooks, with the outcome checks: every node's flannel backend annotation, `wg show flannel-wg` peers, no 8472 rule, and healthy cells. Evidence: the runbook steps marked as rehearsed by 1.2.

## 2. Production

- [ ] 2.1 In an operator window, merge and run the commit that sets `wireguard-native`, before the first agent joins. When the signing cap of `make-cloud-cells-operator-resistant` task 4.8 is ready, apply it in the same window. Evidence: the outcome checks from 1.3, recorded from the live cluster, and a recall on a live cell.
- [ ] 2.2 When the first agent joins, capture a gateway request to a cell on that agent on the private link. Evidence: the capture summary holds only WireGuard UDP to the flannel port and host-network traffic on 6443 and 10250, with no 8472 and no plaintext HTTP.

## 3. Claims

- [ ] 3.1 After 2.1, update `docs/cloud-security-model.md` to state that pod traffic between servers is encrypted, with the enforcement point, the host-traffic limit, and the limit that it does not protect against root on another node. Update the privacy copy (separate repository) to match. Evidence: the copy review against this change.
- [ ] 3.2 Before archiving this change, check that the canonical requirement "An agent node's declared exposure is 443 and restricted SSH" names the flannel backend's port, not VXLAN's. `separate-shared-substrate-control-infrastructure` carries that line. If it has not archived yet, add a MODIFIED block rebased on the canonical text at that time. Evidence: the canonical line after archive.
