## ADDED Requirements

### Requirement: A retained refusal keeps its replay identity

As the one exception to the fresh identity that "A replay commits at most once" gives a replay that stopped before its commit: when its identity holds a retained definitive refusal, the drainer SHALL keep it and report the refusal unchanged. Its lookup SHALL be read-only, indexed and bounded. On a timeout the drainer SHALL look again; after a bounded run of lookup errors it SHALL fail that save with a code naming the lookup. Neither SHALL assign a fresh identity or drop the arguments.

#### Scenario: A retained refusal survives a stop before the queue records it

- **WHEN** a replay is refused definitively and the service stops before the queue records the refusal
- **AND** the service starts again
- **THEN** the save is replayed under the same identity and ends with that refusal
- **AND** nothing is committed

#### Scenario: A refusal lookup that keeps failing ends one save, not the queue

- **WHEN** a replay stopped before its commit and its refusal lookup keeps failing with an error
- **THEN** that save ends failed with a code that names the lookup, keeping its arguments and identity
- **AND** the saves behind it are applied
