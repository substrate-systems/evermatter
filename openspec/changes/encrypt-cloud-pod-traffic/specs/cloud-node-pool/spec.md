## ADDED Requirements

### Requirement: Pod traffic between nodes is encrypted

The cluster SHALL carry all pod traffic between nodes through flannel's `wireguard-native` backend, so that WireGuard encrypts and authenticates every packet between nodes over any private link. The cluster SHALL NOT accept flannel VXLAN between nodes, except after an operator rollback, which the security model and the privacy page SHALL then report. Host-network traffic (kubelet, API server, disk unlock) is out of scope and keeps its own TLS or Tang's protocol.

#### Scenario: A request crosses nodes

- **WHEN** the gateway on the server forwards a request to a cell on an agent
- **THEN** a capture on the private link of the packets between the two nodes' private addresses, excluding Tang's port 7500, and of any packet that carries the cell's pod IP, shows only UDP to flannel's WireGuard port and host-network traffic to the API server (6443) and kubelet (10250), with no VXLAN packet, no packet that carries a pod IP and no plaintext HTTP
- **AND** a capture inside the tunnel of the packets between the gateway's and the cell's pod IPs holds the request

#### Scenario: A node sends VXLAN

- **WHEN** a VXLAN packet from another cluster node reaches a node on UDP 8472
- **THEN** the node's firewall drops it

### Requirement: Every node can carry flannel's WireGuard

Flannel's WireGuard port SHALL differ from the port of any WireGuard private link on the same host. The MTU that flannel gives a pod SHALL leave room for flannel's WireGuard overhead on the smallest link in use. K3s SHALL NOT be configured on a node where the WireGuard kernel module cannot load.

#### Scenario: A host whose private link is WireGuard

- **WHEN** a node joins over a WireGuard private link
- **THEN** flannel's WireGuard listens on a different port, and a don't-fragment pod packet at the pod MTU crosses both layers while one a byte larger than the pod MTU is refused

#### Scenario: A node without the WireGuard module

- **WHEN** the platform run reaches a node whose kernel cannot load the WireGuard module
- **THEN** the run stops before it configures K3s on that node, and names the missing module

### Requirement: A pod keeps its MTU across a backend switch

A pod keeps the MTU it started with until it next starts. After a switch to WireGuard, a pod that started on VXLAN SHALL still exchange TCP traffic, and packets no larger than the WireGuard pod MTU, with a pod on another node that started on WireGuard. After a rollback, a pod that started on WireGuard has the smaller MTU, which fits the VXLAN path.

#### Scenario: A pod from before the switch

- **WHEN** a pod that started on VXLAN exchanges traffic with a pod on another node that started on WireGuard
- **THEN** a don't-fragment packet at the WireGuard pod MTU and a TCP transfer cross between them both ways

#### Scenario: Pods kept across a rollback

- **WHEN** the backend rolls back to VXLAN and no pod restarts
- **THEN** the same packet and transfer cross between those pods both ways

### Requirement: The pod network backend changes only in a rehearsed window

The backend SHALL change only through a reviewed configuration change, run in an operator window, with a rehearsed rollback. The switch SHALL run only on a cluster with one server and no agent, before the first agent joins. If a later run has reverted the switched backend, the operator MAY restore it with agents joined, by a whole-fleet run from current `main` in an operator window.

#### Scenario: Rollback

- **WHEN** a new reviewed commit sets the backend back to `vxlan` and the operator runs it in a window
- **THEN** pod traffic between nodes runs over VXLAN again, and the rehearsal has already run the role handler's steps by hand, not the full role, on the pinned K3s version
