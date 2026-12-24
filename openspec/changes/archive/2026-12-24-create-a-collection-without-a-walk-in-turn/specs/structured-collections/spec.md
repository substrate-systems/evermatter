## ADDED Requirements

### Requirement: The create of a collection walks no files in its turn

When a served vault with an enrolled store creates a collection, also one that a row save starts, the thread that sends the save SHALL list the file declarations before the save's turn. The store thread, and a request that holds the vault boundary, SHALL NOT walk the managed folder for it. A listing SHALL serve only its own request. A caller without a listing SHALL walk. A row save into an existing collection by its path SHALL NOT walk.

#### Scenario: Another save arrives during the walk

- **WHEN** a create walks a large vault and another save arrives
- **THEN** the other save commits before the create does

#### Scenario: A create waits in the queue

- **WHEN** the service queues a create and applies it later
- **THEN** the worker that applies it lists the files again before the create's turn

#### Scenario: The store thread finishes a create

- **WHEN** the store thread finishes a create that stayed pending
- **THEN** it walks the files itself, and an overlapping file collection keeps the create pending

### Requirement: A create refuses a file collection that came after its listing

Each file check of a create SHALL read again every manifest that the listing names, and SHALL look at the new collection's own paths on the disk. A save of Evermatter that places a declaration after the listing SHALL add it, or the create SHALL walk. An overlapping or unreadable declaration, or a folder that another program made on these paths, SHALL refuse the create, or keep a committed one pending.

#### Scenario: A save adds an overlapping file collection

- **WHEN** a save places a file collection over the new collection's paths after the listing and before the create's turn
- **THEN** the create is refused and nothing is created

#### Scenario: Another program writes at the new paths

- **WHEN** another program writes a declaration at the new collection's manifest path after the listing
- **THEN** the create is refused, or stays pending when it had committed, and the marker does not name it

#### Scenario: Another program makes a folder on the new paths

- **WHEN** a folder that the listing does not hold, and that no save made, appears on the new collection's paths
- **THEN** the create is refused, or stays pending when it had committed, and a new call lists the files again

### Requirement: One hold proves the store's chain once

Under one hold of the vault boundary, a create or its resume SHALL prove the store's chain from its first transaction once. Each later proof in that hold SHALL start from the head that the same hold proved, and SHALL refuse when the store no longer records that head. A head that this hold did not prove SHALL NOT be a start.

#### Scenario: A create checks the chain several times

- **WHEN** a create checks the chain before its commit, after it and after the publication
- **THEN** the first check covers the whole chain and the later ones only the transactions after the proved head
