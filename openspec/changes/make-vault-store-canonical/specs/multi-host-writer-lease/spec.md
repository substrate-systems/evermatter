## REMOVED Requirements

### Requirement: Opt-in multi-host coordination

**Reason**: The owner ruled on 2026-11-27 that one machine owns each vault, and other machines reach it through the connector. Writer coordination across machines is removed.
**Migration**: In `writer-lease-fencing`, "Single-host writer coordination" carries the uncoordinated default and the single-host topology, "Single-host coordinator origin" its loopback rules, and "Single-host session authority" and "Single-host doctor" its session and doctor rules. "A configuration for several machines refuses at start" replaces the multi-host default: a coordinator URL without the topology, or the topology `multi-host`, now refuses at start with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED`. To move, first stop the service on every machine that does not own the vault, and wait until file sync, where it copies the vault, has copied their changes to the owning machine; a machine still on an older release would otherwise write under the old shared coordinator and fork the vault. Then run the coordinator on the owning machine at a loopback origin, and set `EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host` with that loopback `EVERMATTER_WRITER_LEASE_URL`. When the service then refuses with `COLLECTION_STORE_ADOPTION_REQUIRED`, because the store already holds the vault's collections, run `evermatter collections adopt-local` as the refusal names. The other machines reach the vault through the owning machine's connector. The "Single-host writer lease" section of `docs/deployment.md` gives the settings.

### Requirement: Exactly one active writer

**Reason**: Writer coordination now runs on one machine, so this capability no longer owns it.
**Migration**: "Exactly one active writer" in `writer-lease-fencing`, for the processes on the owning machine.

### Requirement: Lease lifecycle and automatic takeover

**Reason**: Takeover by another machine is removed; renewal and takeover on the owning machine remain.
**Migration**: "Lease lifecycle and automatic takeover" in `writer-lease-fencing`.

### Requirement: Stale-writer fencing

**Reason**: Writer coordination now runs on one machine, so this capability no longer owns it.
**Migration**: "Stale-writer fencing" in `writer-lease-fencing`.

### Requirement: Uniform mutation gate

**Reason**: Writer coordination now runs on one machine, so this capability no longer owns it.
**Migration**: "Uniform mutation gate" in `writer-lease-fencing`.

### Requirement: Fail-closed mutations and available reads

**Reason**: Writer coordination now runs on one machine, so this capability no longer owns it.
**Migration**: "Fail-closed mutations and available reads" in `writer-lease-fencing`.

### Requirement: Retry-safe mutation identity

**Reason**: Explicit idempotency keys do not depend on writer coordination, and `retry-safe-mutations` already specifies them for every deployment.
**Migration**: "Explicit idempotency remains authoritative across surfaces" in `retry-safe-mutations` keeps key replay and the `IDEMPOTENCY_KEY_REUSED` rejection, with or without coordination.

### Requirement: Role and lease health visibility

**Reason**: Writer coordination now runs on one machine, so this capability no longer owns it.
**Migration**: "Role and lease health visibility" in `writer-lease-fencing`.

### Requirement: Provider-neutral coordinator contract

**Reason**: A coordinator shared by several machines is removed; the contract now serves the coordinator on the owning machine.
**Migration**: "Provider-neutral coordinator contract" in `writer-lease-fencing`.

### Requirement: Replication-mechanism independence

**Reason**: Evermatter no longer coordinates replicas on several machines, so it states no rule about how they replicate. Copies on another machine, such as a manual cold standby, are the operator's own arrangement.
**Migration**: "Store mode requires a single-host coordinator" in `writer-lease-fencing` keeps the store refusals: a configuration for several machines refuses with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED`, which replaces `VAULT_STORE_MULTI_HOST`, and an install with no coordinator refuses with `COLLECTION_STORE_COORDINATION_REQUIRED`.
