## REMOVED Requirements

### Requirement: Vector Table Synchronization

**Reason**: No release keeps `vec0` tables any more, so a sidecar write has only the blob tables to change.

**Migration**: None needed. The blob tables were always the source of truth.
