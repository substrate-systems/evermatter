## ADDED Requirements

### Requirement: The writer lease and the local boundary remain separate

On the one machine that owns a self-hosted vault, when writer-lease coordination is configured, the strongly consistent single-host writer lease SHALL select one writable process, while each selected process and each hosted tenant cell SHALL use the local process-safe boundary to serialize its own service and background-worker processes. A local holder sidecar MUST remain local runtime state and MUST NOT be treated as a cross-machine lease or synced vault content.

#### Scenario: One machine owns the vault

- **WHEN** the owning machine runs a coordinated service and other machines reach the vault through its connector
- **THEN** the writer lease permits only its current holder to mutate
- **AND** the current holder's service and worker processes serialize through their local OS boundary

#### Scenario: Hosted tenants use isolated cells

- **WHEN** two hosted tenants mutate physically isolated vault cells
- **THEN** they do not share a local boundary
- **AND** writers inside each individual cell still serialize through that cell's process-safe boundary

## REMOVED Requirements

### Requirement: Remote And Local Coordination Remain Separate

**Reason**: Its first scenario has two machines serve one synchronized vault under one writer lease, which `make-vault-store-canonical` removes: one machine owns each vault.
**Migration**: "The writer lease and the local boundary remain separate" keeps the separation of the lease from the local boundary on the owning machine, and keeps the hosted-cell scenario unchanged.
