## ADDED Requirements

### Requirement: K3s server-token and upload-key rotation runs through the operator rotation procedure

The repository SHALL document the rotation procedure in the runbook and implement it in the rotation script. The script SHALL:

- require explicit age recipients, print their public keys and refuse an empty set;
- refuse a non-tmpfs/ramfs work directory, a dirty tree outside its own outputs, a NotReady node and an unexpected Terraform plan;
- print no secret;
- keep its non-secret step state on disk and secrets only in the tmpfs work directory;
- continue a rerun after a reboot.

An agent session cannot read these credentials only once root SSH leaves agent enrolment and the SOPS age identity moves to operator-only custody, which another programme owns.

#### Scenario: Recipients shown and an empty set refused

- **WHEN** the operator starts the rotation script with explicit age recipients
- **THEN** it prints their public keys before running a step
- **AND** an invocation without a recipient is refused

#### Scenario: Rotation resumes after a reboot

- **WHEN** the operator reruns the rotation with the same arguments after a reboot
- **THEN** non-secret step state lets it continue without repeating completed secret handoffs

#### Scenario: K3s credentials need rotation

- **WHEN** the K3s server token or etcd snapshot upload key is rotated
- **THEN** the operator runs the documented server-token and upload-key rotation procedure and no agent session performs it
- **AND** an agent-token rotation follows the separate documented agent-token procedure

### Requirement: The access runbook names operator-only access

`cloud-operator-access.md` SHALL name root SSH, `exomem-admin` sudo, the admin kubeconfig and production Ansible runs as operator-only access. Production Ansible runs SHALL include `site.yml`, the convergence gate and the host procedures that log in as `exomem-admin` with become. The runbook SHALL state that this change neither time-bounds nor audits that access.

An agent session cannot read the K3s token or etcd snapshot key credentials only once root SSH leaves agent enrolment and the SOPS age identity moves to operator-only custody, which another programme owns.

#### Scenario: Agent session requests root access

- **WHEN** work is assigned to an agent session
- **THEN** it receives no root SSH credential, `exomem-admin` sudo identity, admin kubeconfig or production Ansible authority

#### Scenario: Production Ansible is required

- **WHEN** `site.yml`, the convergence gate or a host procedure must run against production
- **THEN** the operator runs it outside an agent session as `exomem-admin` with become
