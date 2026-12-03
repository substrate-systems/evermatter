## ADDED Requirements

### Requirement: A retained refusal keeps its replay identity

As the one exception to the fresh identity that "A replay commits at most once" gives a replay that stopped before its commit: when that replay's identity holds a retained definitive refusal, the drainer SHALL keep the identity and report the refusal unchanged. Its lookup SHALL be read-only, indexed and bounded; when it cannot answer in time, the drainer SHALL wait and look again, never assign a fresh identity.

#### Scenario: A retained refusal survives a stop before the queue records it

- **WHEN** a replay is refused definitively and the service stops before the queue records the refusal
- **AND** the service starts again
- **THEN** the save is replayed under the same identity and ends with that refusal
- **AND** nothing is committed
