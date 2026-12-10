## 1. K3s role

- [x] 1.1 Render token-file and agent-token-file references and remove tokens and etcd keys from the server configuration.
- [x] 1.2 Render the agent join token as a token-file reference.
- [x] 1.3 Install root-only token files, the etcd environment file and the snapshot helper.
- [x] 1.4 Refuse a selected server token other than the token the server runs, except on the converge that follows a cluster-reset restore with the restore input.
- [x] 1.5 Remove the join-token file with a removed agent.

## 2. Rotation procedure

- [x] 2.1 Add the operator-only rotation script and its resumable state machine.
- [x] 2.2 Cover its refusals, rotation, token probes and output hygiene with fake-transport tests.

## 3. Documentation

- [x] 3.1 Document operator-only identities, production Ansible and credential custody.
- [x] 3.2 Update the etcd restore and on-demand snapshot procedures for the environment file and helper.
- [x] 3.3 Document the server-token and upload-key rotation procedure, and an etcd restore order that the guard admits.

## 4. Rehearsal

- [x] 4.1 Extend the K3s-link rehearsal with token-file configuration, guard, rotation, re-save and refusal checks.
- [ ] 4.2 Confirm the K3s-link rehearsal passes in CI.

## 5. Rollout

- [ ] 5.1 The operator converges the server with the hardened role. Expected result: after the rollout, the next scheduled S3 snapshot record (`ETCDSnapshotFile`) is READY.
- [ ] 5.2 The operator performs the next credential rotation through the rotation script, only after the whole credential-custody programme has landed: root SSH has left agent enrolment; the SOPS age identity has moved to operator-only custody; the HCP Terraform state of the durability root has become operator-only, since step 12 escrows the new upload key from that state's outputs; and decrypts run where agents cannot reach.
- [ ] 5.3 Archive this change only after the credential-custody programme lands and tasks 4.2, 5.1 and 5.2 are complete.
