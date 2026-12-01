## ADDED Requirements

### Requirement: Pod traffic between nodes is encrypted

The cluster SHALL carry all pod traffic between nodes through flannel's `wireguard-native` backend, so that WireGuard encrypts and authenticates every packet between nodes over any private link. The cluster SHALL NOT accept flannel VXLAN between nodes, except after an operator rollback, which the security model SHALL then report. Host-network traffic (kubelet, API server, disk unlock) is out of scope and keeps its own TLS or Tang's protocol.

#### Scenario: A request crosses nodes

- **WHEN** the gateway on the server forwards a request to a cell on an agent
- **THEN** a capture on the private link shows only UDP to flannel's WireGuard port, with no VXLAN packet and no plaintext HTTP

#### Scenario: A node sends VXLAN

- **WHEN** a VXLAN packet from another cluster node reaches a node on UDP 8472
- **THEN** the node's firewall drops it

### Requirement: Every node can carry flannel's WireGuard

Flannel's WireGuard port SHALL differ from the port of any WireGuard private link on the same host. The pod MTU SHALL leave room for flannel's WireGuard overhead on the smallest link in use. K3s SHALL NOT be configured on a node where the WireGuard kernel module cannot load.

#### Scenario: A host whose private link is WireGuard

- **WHEN** a node joins over a WireGuard private link
- **THEN** flannel's WireGuard listens on a different port, and a don't-fragment packet at the pod MTU crosses both layers while a packet one byte larger is refused

#### Scenario: A node without the WireGuard module

- **WHEN** the platform run reaches a node whose kernel cannot load the WireGuard module
- **THEN** the run stops before it configures K3s on that node, and names the missing module

### Requirement: The pod network backend changes only in a rehearsed window

The backend SHALL change only through a reviewed configuration change, run in an operator window, with a rehearsed rollback. While the cluster has one server and no agent, the switch SHALL happen before the first agent joins.

#### Scenario: Rollback

- **WHEN** the operator reverts the backend change in a window
- **THEN** pod traffic between nodes runs over VXLAN again, and the rehearsal has already run the same steps on the pinned K3s version

## MODIFIED Requirements

### Requirement: An agent node's declared exposure is 443 and restricted SSH

The agent firewall SHALL declare exactly two inbound rules:

- TCP 443 from any address;
- TCP 22 only from the declared administrator CIDRs.

It MUST NOT declare any other inbound rule. K3s cluster traffic SHALL use only the private network. On every K3s node, the host firewall SHALL admit these only from the other nodes' declared private addresses, on the private interface:

- the K3s API, on the server;
- the flannel backend's port;
- the kubelet port.

It SHALL converge those rules to the current inventory on every run.

#### Scenario: Declared agent firewall

- **WHEN** the agent firewall is planned for any non-empty set of agents
- **THEN** its inbound rules are exactly TCP 443 from anywhere and TCP 22 from the administrator CIDRs

#### Scenario: A node leaves the inventory

- **WHEN** a K3s node's address is no longer in the inventory, and the join or removal playbook runs
- **THEN** no remaining node's host firewall still admits that address on the inter-node ports

#### Scenario: Control database on the same subnet

- **WHEN** the host firewall rules are rendered for any inventory
- **THEN** no inter-node rule names the control database's address or the subnet as a whole
