## ADDED Requirements

### Requirement: The store takes typed commands

Every request that the serving process sends to a vault's store SHALL be a typed command. A command SHALL name its operation and carry its principal, policy snapshot and request budget. The store SHALL NOT run code that a caller supplies. One schema SHALL define every command and reply, and every engine SHALL bind to that schema.

#### Scenario: A callable never reaches the store

- **WHEN** a change passes a function to the store instead of a command
- **THEN** the check that guards the store boundary fails and names the call site

#### Scenario: A binding that drifts from the schema fails

- **WHEN** a change adds a field to the command schema and does not regenerate one engine's bindings
- **THEN** the schema drift test fails and names that engine

### Requirement: A command carries the save split's validity stamp

A command decided outside the store SHALL carry the validity stamp that the save split defines. The stamp holds the page revisions read, the registry revisions, the configuration entries and the policy generation. This capability SHALL add no stamp key of its own.

#### Scenario: A command names every key of its stamp

- **WHEN** the serving process decides a save under a registry overlay and a configuration entry
- **THEN** the save's command carries the page revisions, the registry revisions, the configuration entries and the policy generation under which the serving process decided it

### Requirement: A command decided on stale state changes nothing

The store SHALL apply a command only when every key of its stamp still holds. Otherwise the store SHALL refuse the command as retryable and change nothing.

#### Scenario: The store refuses a save decided on a moved page revision

- **WHEN** the serving process decides a save against a page at one revision
- **AND** another commit moves that page before the save's command reaches the store
- **THEN** the store refuses the command as retryable
- **AND** the store's rows are the same before and after the refusal

#### Scenario: The store refuses a save decided under an old registry revision

- **WHEN** the serving process decides a save under one registry revision
- **AND** the registry moves before the save's command reaches the store
- **THEN** the store refuses the command as retryable and changes nothing

### Requirement: A stale refusal is retried once, then the save runs whole

After a stale refusal, the serving process SHALL decide the save again at most once. A second stale refusal SHALL send the save down the whole path. Stale refusals SHALL stay at or under 1% of saves in the contended cell of the store load drill.

#### Scenario: A save refused twice runs whole

- **WHEN** the store refuses a save's command as stale
- **AND** refuses the save's second decision as stale too
- **THEN** the serving process sends the save down the whole path
- **AND** the save does not take a third decision outside the store

### Requirement: A save without a stamp runs whole under a reservation

A save that cannot carry a stamp SHALL run whole. A restricted caller, unmatched status dependencies and a stale definitions witness each make a save stampless. For a whole save, the store SHALL hold its queue for that one save, for at most the save's remaining budget. It SHALL commit no other command in between. A reservation that expires SHALL commit nothing and return a retryable refusal.

#### Scenario: A restricted caller's save runs whole

- **WHEN** a restricted caller saves a page
- **THEN** the store reserves its queue for that save
- **AND** no other command commits between the save's decision and its commit

#### Scenario: An expired reservation commits nothing

- **WHEN** a whole save's reservation reaches the save's remaining budget before its commit
- **THEN** the store commits nothing for that save
- **AND** the serving process receives a retryable refusal

### Requirement: A decision under a reservation never waits on the store queue

While it holds a reservation, the serving process SHALL decide the save from reads beside the store. It SHALL send that store no command other than the save's commit until the reservation ends. The reservation's expiry then bounds a decision that overruns.

#### Scenario: A decision under a reservation does not wait on the store queue

- **WHEN** the serving process decides a whole save under a reservation
- **THEN** it reads the state it needs beside the store
- **AND** it sends the store no command other than the save's commit until the reservation ends

### Requirement: Every store engine answers the same commands the same way

Given the same commands in the same order, the Python and Rust engines SHALL produce the same replies, stored rows and refusals. One adapter SHALL serve the command interface over both engines, and one black-box suite SHALL drive both engines through it. While both engines exist, a change to either engine SHALL merge only when the suite passes on both.

#### Scenario: The black-box suite runs on both engines

- **WHEN** CI runs the black-box store suite
- **THEN** each test runs once on the Python engine and once on the Rust engine
- **AND** a difference in a reply, a stored row or a refusal fails the test and names the engine

### Requirement: Every store engine opens the store with the same durability settings

Every engine SHALL open the store with the same journal mode, synchronous level, foreign-key enforcement, automatic checkpoint setting and journal size limit. Every engine SHALL checkpoint by the same rule. A test SHALL read these settings from each engine's write connection.

#### Scenario: The engines' durability settings match

- **WHEN** the durability-settings test opens a vault's store on each engine
- **THEN** each engine's write connection reports the same values for every durability setting

### Requirement: A store process reports every commit to the serving process

A store that runs in its own process SHALL send the serving process a notice for every commit. The notice SHALL carry the commit's revision, its changed paths, and its accounting outcome: collection-free, accounted with the collections that it names, or unaccounted. The writer SHALL report a commit as unaccounted when a statement changes a collection table outside the collections that its command declared. The serving process SHALL run its commit hooks from the notice.

#### Scenario: A commit in the store process runs the serving process's hooks

- **WHEN** a store process commits a save of one page
- **THEN** the serving process runs its commit hooks for that page

#### Scenario: A statement outside the declared collections makes the commit unaccounted

- **WHEN** a command declares one collection and one of its statements changes another collection's table
- **THEN** the commit's notice reports the commit as unaccounted

### Requirement: The serving process drops kept view decisions by the release-cache rule

The serving process SHALL apply the release cache's drop rule to each notice unchanged. A collection-free commit drops nothing. An accounted commit drops the decisions of the collections that it names and every decision with no owning collection. Every other commit drops every kept decision. A store process SHALL announce a commit that drops kept decisions before its `COMMIT`, and SHALL commit only after the serving process acknowledges.

#### Scenario: A commit that names a collection drops its decisions and the unowned ones

- **WHEN** an accounted commit names one collection
- **THEN** the serving process drops that collection's kept view decisions
- **AND** it drops every kept decision with no owning collection
- **AND** it keeps the decisions of every other collection

#### Scenario: An unaccounted commit drops every kept decision

- **WHEN** a notice reports a commit as unaccounted
- **THEN** the serving process drops every kept view decision

#### Scenario: A read beside the store never pairs a new commit with a stale decision

- **WHEN** a store process is about to commit a change that drops kept decisions
- **THEN** it waits for the serving process to acknowledge the announcement before its `COMMIT`
- **AND** a read beside the store that sees the commit decides afresh

### Requirement: A read beside the store sees every acknowledged commit

A read beside the store SHALL see every commit that the store acknowledged before the read began. This holds on the reader's own connection, whichever engine serves the vault. A read that follows its caller's own command SHALL wait for the revision in that command's reply.

#### Scenario: A reader beside the Rust store sees an acknowledged save

- **WHEN** the Rust engine acknowledges a save
- **AND** a read beside the store begins after the acknowledgement
- **THEN** the read sees the saved page at the acknowledged revision

#### Scenario: A caller reads its own save

- **WHEN** a caller's save command returns a reply with its commit revision
- **AND** the caller then reads the saved page
- **THEN** the read waits for that revision and sees the save

### Requirement: The store engine is a per-vault setting

Each vault SHALL have a store engine setting, `python` or `rust`, and the default SHALL be `python`. The service SHALL apply a changed setting at the vault's next store start and SHALL leave every other vault's engine unchanged. A host without the native build SHALL serve the Python engine. Status SHALL name the engine that serves each vault and, when it is not the configured one, the reason.

#### Scenario: One vault switches and another stays

- **WHEN** an operator sets one vault's engine to `rust` and restarts its store
- **THEN** that vault's commands run on the Rust engine
- **AND** every other vault keeps the engine it had

#### Scenario: A host without the native build

- **WHEN** an operator sets a vault to `rust` on a host where the native build is missing
- **THEN** the Python engine serves the vault
- **AND** status names the Python engine and says that the native build is missing

### Requirement: A vault rolls back to the Python engine without a conversion

Switching a vault from the Rust engine back to `python` SHALL need no conversion of its store files. The switch SHALL lose no write that the Rust engine acknowledged.

#### Scenario: A vault rolls back to the Python engine

- **WHEN** an operator sets a vault on the Rust engine back to `python` and restarts its store
- **THEN** the Python engine opens the same store files without a conversion
- **AND** every write that the Rust engine acknowledged is present

### Requirement: A store process failure leaves the serving process up

When a vault's Rust store process exits unexpectedly, the serving process SHALL keep running. It SHALL refuse that vault's store requests as retryable until the store is back, and SHALL restart the store process. Every write that the store acknowledged before the exit SHALL survive.

#### Scenario: The store process dies mid-stream

- **WHEN** a test kills the Rust store process while saves arrive
- **THEN** the serving process refuses each save that arrives while the store is down as retryable
- **AND** every save acknowledged before the kill is present after the restart

### Requirement: Repeated store process failures return the vault to the Python engine

After repeated exits of a vault's Rust store process within a window, the serving process SHALL serve that vault on the Python engine. The fallback SHALL last for the rest of the serving process's life. It SHALL first prove that no old store process holds the vault's writer. Status SHALL report the fallback and its reason.

#### Scenario: Repeated exits return the vault to the Python engine

- **WHEN** the Rust store process exits repeatedly within the window
- **THEN** the serving process waits until no old store process holds the writer
- **AND** it serves the vault on the Python engine and reports the fallback in status

### Requirement: No native module in the serving process opens a SQLite file

A native module that the serving process loads SHALL NOT link a SQLite library and SHALL NOT open a SQLite file. Only the separate store process SHALL write a store database through a native SQLite library.

#### Scenario: A native module that links SQLite fails the build

- **WHEN** a build of a native module for the serving process links a SQLite library
- **THEN** the build check fails and names the module
