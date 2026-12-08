## ADDED Requirements

### Requirement: K3s server-token and upload-key rotation runs through the operator rotation procedure

The repository SHALL document the K3s server-token and etcd upload-key rotation as a runbook procedure that the operator rotation script implements; the agent token SHALL keep its own procedure. The script SHALL require explicit age recipients, refuse a non-tmpfs work directory, a dirty tree, a NotReady node and an unexpected Terraform plan, print no secret value, and resume after a reboot from on-disk step state.

#### Scenario: Recipients shown and an empty set refused

- **WHEN** the operator starts the rotation script with explicit age recipients
- **THEN** it prints their public keys before running a step and hands exactly those recipients to the ciphertext handoff
- **AND** an invocation without a valid recipient is refused before any step

#### Scenario: Unsafe conditions refused

- **WHEN** the work directory is not tmpfs or ramfs, the tree is dirty outside the script's own outputs, a node is NotReady, or the Terraform plan is not the single upload-key replacement
- **THEN** the script refuses before changing anything and prints no secret value

#### Scenario: Rotation resumes after a reboot

- **WHEN** the operator reruns the rotation with the same arguments after a reboot emptied the tmpfs work directory
- **THEN** the run continues from the first incomplete step, keeps the ciphertexts it already recorded byte for byte, and plans the upload-key replacement again if the saved plan was lost

#### Scenario: K3s credentials need rotation

- **WHEN** the K3s server token or etcd snapshot upload key is rotated
- **THEN** the operator runs the documented server-token and upload-key procedure
- **AND** an agent-token rotation follows the separate documented agent-token procedure

### Requirement: The access runbook names operator-only access

The operator access runbook SHALL name the routine reader as the only agent identity, and root SSH, `exomem-admin` sudo, the admin kubeconfig and production Ansible runs as operator-only access. It SHALL state that this access is neither time-bounded nor audited, and that the boundary depends on root SSH leaving agent enrolment and the SOPS age identity moving to operator-only custody, which another programme owns.

#### Scenario: Reader of the access runbook

- **WHEN** an operator reads who may hold which identity
- **THEN** the runbook names the operator-only access, says it is not time-bounded or audited, and names the custody dependency
