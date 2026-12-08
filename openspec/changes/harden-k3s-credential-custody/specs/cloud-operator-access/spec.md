## ADDED Requirements

### Requirement: Agent sessions hold only the routine reader

An agent session SHALL hold no production identity beyond the routine reader. Root SSH to a node, `exomem-admin` with sudo, the admin kubeconfig and production Ansible runs SHALL be operator break-glass outside any agent session. Production Ansible runs SHALL include `site.yml`, the convergence gate and the host procedures that log in as `exomem-admin` with become. K3s credential rotation SHALL be operator-only and SHALL use the documented rotation procedure.

#### Scenario: Agent session requests root access

- **WHEN** work is assigned to an agent session
- **THEN** it receives no root SSH credential, `exomem-admin` sudo identity, admin kubeconfig or production Ansible authority

#### Scenario: Production Ansible is required

- **WHEN** `site.yml`, the convergence gate or a host procedure must run against production
- **THEN** the operator runs it outside an agent session as `exomem-admin` with become

#### Scenario: K3s credentials need rotation

- **WHEN** the K3s server token, agent token or etcd snapshot upload key is rotated
- **THEN** the operator runs the documented rotation procedure and no agent session performs it
