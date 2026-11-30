## ADDED Requirements

### Requirement: A Store-Mode Save Occupies The Store Thread Only For Its Commit Unit

In a store-mode vault, a governed save that declares a commit unit SHALL run its preflight on the request worker and only the commit unit on the collection store thread. The commit unit SHALL hold the boundary, the stamp check, source closure, the commit transaction, the generation bump and the outcome record. Routing, reads, the corpus context, contract evaluation and advice MUST NOT run on the store thread.

#### Scenario: A slow preflight does not delay another save

- **WHEN** one save's preflight takes several seconds
- **THEN** another save's commit unit runs on the store thread without waiting for it
- **AND** a read at the last commit completes without waiting for it

#### Scenario: The commit unit holds one transaction

- **WHEN** a save's commit unit runs
- **THEN** page bytes, audit rows, projection intents and derivation intents commit in one transaction
- **AND** the save's reply follows that transaction and its outcome record

### Requirement: A Save's Preflight Reads One Revision And Never Writes

A save's preflight SHALL read every input from one store revision, through a snapshot that refuses writes. A write that a preflight attempts MUST fail loudly. A preflight MUST NOT run on the store thread as a fallback when no writer is open. It SHALL open the writer first, then prepare.

#### Scenario: A commit lands between two reads of one preflight

- **WHEN** another save commits after a preflight read a page and before it reads that page's relationships
- **THEN** both reads answer at the revision the preflight began with

#### Scenario: A preflight attempts a write

- **WHEN** code in a preflight attempts a write
- **THEN** the attempt fails with an error and nothing commits

#### Scenario: No writer is open

- **WHEN** a save arrives while the store has no open writer
- **THEN** the writer opens before the preflight reads
- **AND** the preflight does not run on the store thread

### Requirement: A Moved Revision Returns The Save To Its Worker

When the store revision has moved since a save's preflight, the commit unit SHALL NOT revalidate. It SHALL return the save to its worker, which revalidates at the new revision and resubmits until the save's answer budget runs out. The save SHALL then answer the retryable `COLLECTION_STORE_BASIS_MOVED` with `committed: false` and keep its input.

#### Scenario: Another save commits after the preflight

- **WHEN** another save commits a different page after this save's preflight
- **THEN** the commit unit hands the save back without validating again
- **AND** the worker revalidates at the new revision and the save commits once

#### Scenario: The revision keeps moving until the budget ends

- **WHEN** every resubmission finds the revision moved and the answer budget runs out
- **THEN** the save answers `COLLECTION_STORE_BASIS_MOVED` with `committed: false`
- **AND** the caller's input is kept and nothing committed

#### Scenario: A stale page is still refused inside the transaction

- **WHEN** a page's stored bytes at commit differ from the bytes the preflight read
- **THEN** the per-page path guard refuses the save with `STALE_SEMANTIC_WRITE` inside the commit transaction
- **AND** nothing commits

#### Scenario: A conflicting save keeps its refusal

- **WHEN** two saves target the same title or the same page
- **THEN** the second save receives the refusal it receives today

### Requirement: A Leaf Declares Whether Its Save Splits

A write leaf SHALL declare, as a flag on its command, that it supplies its commit as a unit that can run alone on the store thread. A leaf with the flag runs split. Any other leaf runs whole on the store thread. The choice MUST NOT depend on a list of command names.

#### Scenario: A leaf with the flag runs split

- **WHEN** a command whose declaration carries the flag saves in a store-mode vault
- **THEN** only its commit unit runs on the store thread

#### Scenario: A leaf without the flag is unchanged

- **WHEN** a command without the flag saves in a store-mode vault
- **THEN** it runs whole on the store thread, as before

#### Scenario: A new command joins without a code list

- **WHEN** a new command declares the flag
- **THEN** it runs split without any change to the writer lease

### Requirement: Advice Runs Off The Store Thread And Cannot Change A Committed Outcome

After a save commits, its advisory steps SHALL run off the store thread, and none of them SHALL change the committed outcome. An advisory step that writes SHALL run as its own unit, which makes one attempt and never waits for the store thread.

#### Scenario: Slow advice does not hold the store thread

- **WHEN** a committed save's advice takes several seconds
- **THEN** another save's commit unit runs on the store thread meanwhile

#### Scenario: Advice fails after the commit

- **WHEN** an advisory step fails after its save committed
- **THEN** the save's committed outcome is unchanged

#### Scenario: A writing advisory step meets a busy store thread

- **WHEN** an advisory step that writes finds the store thread busy
- **THEN** it does not wait
- **AND** the save's committed outcome is unchanged

### Requirement: Store-Thread Occupancy Is Recorded Per Take

The collection store SHALL record each request it takes and each background tick: request id, execution mode, call site and seconds on the store thread. Timing SHALL start at the take, so queue wait stays separate. A record SHALL hold no vault content.

#### Scenario: A save's occupancy is attributable

- **WHEN** a save's commit unit runs
- **THEN** its record gives the seconds on the store thread by execution mode and call site
- **AND** the save's queue wait is not part of those seconds

#### Scenario: A background tick is recorded

- **WHEN** the store thread derives owed work for one slice
- **THEN** a record exists for that tick
