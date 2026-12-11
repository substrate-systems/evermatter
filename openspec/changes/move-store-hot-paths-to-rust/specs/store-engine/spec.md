## ADDED Requirements

### Requirement: The store takes typed commands

Every request that the serving process sends to a vault's store SHALL be a typed command. A command SHALL name its operation and carry its principal, policy snapshot and request budget. It SHALL also carry the page revisions it read and the policy generation it was decided under. The store SHALL NOT run code that a caller supplies. One schema SHALL define every command and reply, and both engines SHALL bind to that schema.

#### Scenario: A callable never reaches the store

- **WHEN** a change passes a function to the store instead of a command
- **THEN** the check that guards the store boundary fails and names the call site

#### Scenario: A binding that drifts from the schema fails

- **WHEN** a change adds a field to the command schema and does not regenerate one engine's bindings
- **THEN** the schema drift test fails and names that engine

### Requirement: A command decided on stale state changes nothing

The store SHALL apply a command only when the page revisions and the policy generation that the command carries are still current. Otherwise the store SHALL refuse the command as retryable and change nothing. The serving process SHALL then decide the request again within its request budget.

#### Scenario: The store refuses a save decided on a moved revision

- **WHEN** the serving process decides a save against a page at one revision
- **AND** another commit moves that page before the save's command reaches the store
- **THEN** the store refuses the command as retryable
- **AND** the store's rows are the same before and after the refusal
- **AND** the serving process decides the save again within its request budget

### Requirement: Every store engine answers the same commands the same way

Given the same commands in the same order, the Python and Rust engines SHALL produce the same replies, stored rows and refusals. One adapter SHALL serve the command interface over both engines, and one black-box suite SHALL drive both engines through it. While both engines exist, a change to either engine SHALL merge only when the suite passes on both.

#### Scenario: The black-box suite runs on both engines

- **WHEN** CI runs the black-box store suite
- **THEN** each test runs once on the Python engine and once on the Rust engine
- **AND** a difference in a reply, a stored row or a refusal fails the test and names the engine

### Requirement: A read beside the store sees every acknowledged commit

A read beside the store SHALL see every commit that the store acknowledged before the read began. This holds on the reader's own connection, whichever engine serves the vault.

#### Scenario: A reader beside the Rust store sees an acknowledged save

- **WHEN** the Rust engine acknowledges a save
- **AND** a read beside the store begins after the acknowledgement
- **THEN** the read sees the saved page at the acknowledged revision

### Requirement: The store engine is a per-vault setting

Each vault SHALL have a store engine setting, `python` or `rust`, and the default SHALL be `python`. The service SHALL apply a changed setting at the vault's next store start and SHALL leave every other vault's engine unchanged. A host without the native build SHALL serve the Python engine. Status SHALL name the engine that serves each vault and, when it is not the configured one, the reason.

#### Scenario: One vault switches and another stays

- **WHEN** an operator sets one vault's engine to `rust` and restarts its store
- **THEN** that vault's commands run on the Rust engine
- **AND** every other vault keeps the engine it had

#### Scenario: A host without the native build

- **WHEN** a vault is set to `rust` on a host where the native build is not installed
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
