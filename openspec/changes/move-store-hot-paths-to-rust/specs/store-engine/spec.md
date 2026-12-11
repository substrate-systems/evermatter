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

### Requirement: A derivation apply decided on moved state changes nothing

A derivation apply SHALL carry the queue revision of each page that it derived. The store SHALL refuse the apply as retryable, and change nothing, when one of those revisions has moved since.

#### Scenario: A save after the worker's read makes its derivation apply stale

- **WHEN** the worker derives a page at one revision
- **AND** a save moves that page's revision before the apply reaches the store
- **THEN** the store refuses the apply as retryable and changes nothing

### Requirement: A view tick runs as one reserved unit

In a store process, a view tick SHALL run under a reservation. Its holder SHALL read beside the store and read the view files. It SHALL stage its publications and recheck every path guard, then commit with the reserved revision. No other commit SHALL fall between the tick's reads and its commit. A view tick whose reservation expires SHALL commit nothing.

#### Scenario: No commit falls between a view tick's reads and its commit

- **WHEN** a save reaches the store while a view tick holds a reservation
- **THEN** the save commits only after the tick commits or its reservation expires

#### Scenario: An outside edit before the guard recheck stops the publication

- **WHEN** an outside edit changes a view's file after the tick read it and before the tick rechecks its guard
- **THEN** the tick publishes nothing over that edit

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

While it holds a reservation, the serving process SHALL decide the save from reads beside the store. It SHALL send that store no command other than the save's commit until the reservation ends. The reservation's expiry then bounds a decision that overruns. While it holds a reservation, the store SHALL wait only for the reserved commit or the expiry, and SHALL ask the serving process nothing.

#### Scenario: A decision under a reservation does not wait on the store queue

- **WHEN** the serving process decides a whole save under a reservation
- **THEN** it reads the state it needs beside the store
- **AND** it sends the store no command other than the save's commit until the reservation ends

#### Scenario: A reservation waits on nothing in the serving process

- **WHEN** the store holds a reservation
- **THEN** it waits only for the reserved save's commit or the reservation's expiry
- **AND** a second reserve command waits at most until the first reservation expires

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

### Requirement: A commit records the kept view decisions that it drops

A commit that drops kept view decisions SHALL write one drop record in its own transaction. A commit that accounts for every change and names its collections SHALL record those collections. An unaccounted commit, and a commit that names no collection without being collection-free, SHALL record a drop of every decision. A collection-free commit SHALL write no record. Every engine SHALL write the same records for the same commands.

#### Scenario: A commit that names a collection records it

- **WHEN** a command commits a change to one collection
- **THEN** the store holds a drop record of that commit that names that collection

#### Scenario: A rolled-back command leaves no record

- **WHEN** a command rolls back
- **THEN** the store holds no drop record for it
- **AND** readers keep reusing the kept decisions that it would have dropped

### Requirement: Every writer detects an unaccounted commit the same way

A writer SHALL count each statement that it runs for a command as the change in the connection's total changes around it, trigger changes included. It SHALL treat a commit as unaccounted when the connection's total changes differ from that count. It SHALL also treat a commit as unaccounted when another connection's commit or a schema change moved the store since its last check. Each command SHALL declare the collections that its statements write.

#### Scenario: A change outside the writer's count makes the commit unaccounted

- **WHEN** a statement that the writer did not count changes a row before `COMMIT`
- **THEN** the commit's drop record drops every kept decision

#### Scenario: Another connection's commit drops every kept decision

- **WHEN** another connection commits to the store
- **THEN** the writer's next commit records a drop of every kept decision

#### Scenario: A command declares every collection that it writes

- **WHEN** the black-box suite runs a command that changes rows of a collection
- **THEN** the collections that the command declares include that collection

### Requirement: A reader reuses a kept view decision only when its snapshot holds no drop of it

A reader SHALL check the drop records in its own snapshot before it reuses a kept view decision. It SHALL decide afresh when a later record names the decision's collection or drops every decision. For a decision with no owning collection, any later record SHALL make it decide afresh. It SHALL also decide afresh when its snapshot predates the decision's record or lacks pruned records after it.

#### Scenario: A collection's commit drops its decisions and the unowned ones

- **WHEN** a reader's snapshot holds a commit that names one collection
- **THEN** the reader decides that collection's kept decisions afresh
- **AND** it decides every kept decision with no owning collection afresh
- **AND** it reuses the kept decisions of every other collection

#### Scenario: An unaccounted commit drops every kept decision

- **WHEN** a reader's snapshot holds a drop record that drops every decision
- **THEN** the reader decides every kept view decision afresh

#### Scenario: A store process that exits after its commit leaves no stale decision

- **WHEN** a store process exits after a commit that drops a kept decision and before its notice arrives
- **THEN** a reader whose snapshot holds the commit decides that decision afresh

### Requirement: A row outside its command's declared collections drops every decision

Where a command carries rows for collection tables, the writer SHALL check each row's collection id against the collections that the command declares. A row outside them SHALL make the commit record a drop of every decision. Every engine SHALL read the collection tables and their collection-id columns from one schema source.

#### Scenario: An undeclared collection row drops every decision

- **WHEN** a command declares one collection and carries a row of another collection
- **THEN** the commit's drop record drops every kept decision

### Requirement: A kept view decision is bound to its store's history

A kept decision SHALL hold the sequence and hash of the newest drop record that its snapshot read. Each record's hash SHALL chain the previous record's hash, its own rows and its writer tenure's random id. A reader SHALL reuse a decision only when its snapshot holds that record with that hash. The serving process SHALL close its kept decisions whenever the store's writer tenure ends.

#### Scenario: A restored store never matches a decision from the replaced history

- **WHEN** an operator restores a store to an older state and its writer reuses drop sequences
- **THEN** a reader decides afresh every kept decision from before the restore

#### Scenario: A store restart closes the kept decisions

- **WHEN** the store process exits, restarts or falls back to the Python engine
- **THEN** the serving process reuses no kept decision from the ended tenure

### Requirement: Drop records outlive the kept decisions that read them

The writer SHALL keep every drop record at or after the sequence of the oldest live kept decision that the serving process reports. It SHALL also keep a minimum number of the newest records, which a setting holds. A reader that lacks a pruned record after a decision's SHALL decide that decision afresh.

#### Scenario: Pruning never removes a record that a live decision needs

- **WHEN** the writer prunes drop records
- **THEN** every record at or after the oldest reported live decision's sequence stays

### Requirement: A commit notice only speeds up the serving process's caches

A store process SHALL send a notice for each commit, with the revisions before and after it, its changed paths and its resolver delta. The serving process SHALL run its commit hooks from the notice. The store process SHALL never wait until the serving process reads a notice, and SHALL merge consecutive notices into one when their buffer is full. A lost or late notice SHALL never change what a reader may disclose.

#### Scenario: A commit in the store process runs the serving process's hooks

- **WHEN** a store process commits a save of one page
- **THEN** the serving process runs its commit hooks for that page

#### Scenario: A full buffer merges notices instead of dropping them

- **WHEN** the notice buffer is full and the store process commits again
- **THEN** it merges consecutive notices into one notice for their range
- **AND** the serving process advances its caches across that range from the merged delta

#### Scenario: A gap in the notices runs no hook for the missing commits

- **WHEN** a notice's before revision is not the after revision of the last notice applied
- **THEN** the serving process runs no hook for the missing commits
- **AND** each resident cache catches up from the store's recorded commits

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
