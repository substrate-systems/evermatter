## ADDED Requirements

### Requirement: K3s credentials stay out of the rendered configuration

The server and agent K3s configuration SHALL contain no server token, agent token, join token or etcd snapshot key value. Token-bearing configuration SHALL name root-only `0600` token files, and the etcd snapshot keys SHALL be supplied only through a root-only `0600` environment file read by the server unit. The rendered configuration SHALL retain the non-secret etcd S3 endpoint, region, bucket, folder, retention, timeout and TLS verification settings.

#### Scenario: Server configuration render

- **WHEN** the server configuration is rendered with distinct server token, agent token and etcd key values
- **THEN** it names the token-file paths, contains no token or key value, and contains no `token`, `agent-token`, `etcd-s3-access-key` or `etcd-s3-secret-key` key

#### Scenario: Agent configuration render

- **WHEN** the agent configuration is rendered
- **THEN** it names the join-token file and contains no join-token value

#### Scenario: On-demand snapshot

- **WHEN** an operator takes an on-demand etcd snapshot from a shell
- **THEN** the installed helper loads the root-only environment file before invoking K3s, so the command sends the upload credentials without printing them

### Requirement: A server-token change outside a rotation is refused

Before writing the server token file, the server play SHALL compare a digest of the selected server token with a digest of the password part of the token K3s records as running. A missing or empty state file SHALL pass for first install. A mismatch SHALL stop the play before configuration is changed and SHALL name the required correction: select the version the server runs or rotate first with the operator-only procedure. The comparison SHALL accept a mismatch only when the operator passes `k3s_etcd_restore=true` and K3s's cluster-reset flag file exists, which is only between a cluster-reset restore and the server's first start after it.

#### Scenario: First server install

- **WHEN** no K3s server-token state file exists
- **THEN** validation accepts the selected server token

#### Scenario: Selected token matches the running server

- **WHEN** the selected server token's password digest matches the state file
- **THEN** validation accepts the converge

#### Scenario: Stale selection after rotation

- **WHEN** the selection still names an older server token than the state file records
- **THEN** validation refuses before the token file or configuration changes and prints no token value

#### Scenario: Converge after a cluster-reset restore

- **WHEN** the selected token differs from the post-rotation state token, the operator passes `k3s_etcd_restore=true`, and the reset flag file exists
- **THEN** validation accepts the converge that starts the restored server

#### Scenario: Restore input without a pending reset

- **WHEN** the operator passes `k3s_etcd_restore=true` but no reset flag file exists and the digests differ
- **THEN** validation refuses before the token file or configuration changes
