## ADDED Requirements

### Requirement: K3s server-token and upload-key rotation runs through the operator rotation procedure

The repository SHALL document the rotation of the K3s server token and the etcd snapshot upload key as a runbook procedure, and SHALL implement it as the operator rotation script. The procedure SHALL NOT rotate the agent token, which keeps its own documented procedure. The script SHALL require at least one explicit age recipient, print the recipients' public keys before its first step, seal new ciphertexts only to them whatever `SOPS_AGE_RECIPIENTS` its caller holds, and refuse an empty or malformed set. It SHALL refuse a work directory that is not tmpfs or ramfs, a dirty tree outside its own outputs, a NotReady node and a Terraform plan other than the single upload-key replacement. It SHALL print no secret value. It SHALL keep its non-secret step state in an on-disk state directory and secret temporaries only in the tmpfs work directory, and a rerun with the same arguments after a reboot SHALL continue from the first incomplete step without generating a new value for a ciphertext it already wrote.

This requirement does not make the new values unreadable to agent sessions. That holds only once root SSH leaves agent enrolment and the SOPS age identity moves to operator-only custody, which another programme owns.

#### Scenario: Recipients shown and an empty set refused

- **WHEN** the operator starts the rotation script with explicit age recipients
- **THEN** it prints their public keys before running a step and hands exactly those recipients to the ciphertext handoff
- **AND** an invocation without a valid recipient is refused before any step

#### Scenario: Rotation resumes after a reboot

- **WHEN** the operator reruns the rotation with the same arguments after a reboot emptied the tmpfs work directory
- **THEN** the run continues from the first incomplete step, keeps the ciphertexts it already recorded byte for byte, and plans the upload-key replacement again if the saved plan was lost

#### Scenario: K3s credentials need rotation

- **WHEN** the K3s server token or etcd snapshot upload key is rotated
- **THEN** the operator runs the documented server-token and upload-key procedure
- **AND** an agent-token rotation follows the separate documented agent-token procedure

### Requirement: The access runbook names operator-only access

The operator access runbook SHALL name the routine reader as the only identity an agent session holds, and SHALL name root SSH to a node, `exomem-admin` with sudo, the admin kubeconfig and production Ansible runs (`site.yml`, the convergence gate and the host procedures that log in as `exomem-admin` with become) as operator-only access. It SHALL state that this access is neither time-bounded nor audited, unlike the one-hour break-glass identity. It SHALL also state that nothing in this repository enforces the boundary: the boundary depends on root SSH leaving agent enrolment and the SOPS age identity moving to operator-only custody, which another programme owns.

#### Scenario: Reader of the access runbook

- **WHEN** an operator reads who may hold which identity
- **THEN** the runbook names the operator-only access, says it is not time-bounded or audited, and names the custody dependency
