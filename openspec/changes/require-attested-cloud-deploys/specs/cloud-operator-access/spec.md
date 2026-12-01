## ADDED Requirements

### Requirement: Deploys cannot reach tenant content

A deploy identity SHALL be able to change only container image fields:
- of cells, through cellctl release attempts;
- of named platform workloads.

Admission SHALL accept an image only when it carries a GitHub artifact attestation signed by this repository's release workflow on a release ref, for that workload's image family. A release ref SHALL be a `v*` tag that only the release App can create, move or delete, on an isolated release commit that stays outside the ancestry of `main`, whose source commit `main` contains. The release commit's only parent SHALL be its source commit, and it SHALL differ from that source only by release metadata and generated packages. A write-once origin record on trusted `main` SHALL bind the tag, the source commit and the release commit. The App's signing key SHALL be readable only by workflows running on `main`, and GitHub Actions' own token SHALL NOT be able to create `v*` tags. The release workflow SHALL also refuse to build from a tag that the origin record on trusted `main` does not bind, except that a tag from before the records passes when `main` contains its commit, as a guard against mistakes. Admission SHALL deny any other change by this identity. The identity SHALL NOT be able to read Secrets, or to exec, attach, port-forward, proxy or add ephemeral containers. It SHALL NOT be able to change RBAC, admission policies, volumes or Secrets. A platform change outside an attested image-only update SHALL require the admin tier.

#### Scenario: Attested image rollout

- **WHEN** the deploy identity sets a named platform workload's image to a digest that the release workflow attested for that workload's image family
- **THEN** admission permits the change

#### Scenario: Image pushed outside the release workflow

- **WHEN** the deploy identity sets a workload's image to a registry digest with no release-workflow attestation, or to an attestation for another image family
- **THEN** admission denies the change

#### Scenario: Tag outside the release automation

- **WHEN** a workflow on a branch other than `main` tries to read the release App's key, or any credential other than the release App creates, moves or deletes a `v*` tag
- **THEN** the environment withholds the key or the repository refuses the tag, so no release attestation exists for a source that `main` does not contain

#### Scenario: Deploy identity widens its access

- **WHEN** the deploy identity changes a workload's volumes, command or service account, or any RBAC or admission object
- **THEN** admission denies the change

#### Scenario: Deploy identity opens a shell

- **WHEN** the deploy identity requests exec in a cell namespace
- **THEN** the API server denies the request
