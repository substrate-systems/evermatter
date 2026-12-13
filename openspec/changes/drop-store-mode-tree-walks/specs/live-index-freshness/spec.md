## ADDED Requirements

### Requirement: The listing cache serves listings only when the premise is proven

The listing cache SHALL serve a corpus listing only when it is `on` and its lease holds. It SHALL start `unproven`, and turn `on` only after a startup probe passes on the vault's own device, unless a mismatch record exists. It SHALL probe only in its own subfolder of the vault's machine-local state folder, never in the vault, when that folder is writable and on the vault's volume, after the subfolder's time is older than the racy window. A failed probe SHALL turn the cache `off`.

#### Scenario: A filesystem whose folder times do not move

- **WHEN** the startup probe creates and removes an entry and the folder's key does not move
- **THEN** the cache turns `off` with the probe's reason
- **AND** every corpus read lists every folder as today

### Requirement: Only a probe on the vault's own device turns the cache on

A vault's cache SHALL leave `unproven` only when a probe passes on the vault's own device, which turns it `on` unless a mismatch record exists; when a probe fails or a comparison finds a mismatch, which turns it `off`; or when the rollback setting turns it `disabled`. A whole comparison SHALL NOT turn the cache `on`. When the vault root's device differs from the one on which the process's probe passed, the process SHALL return to `unproven`.

#### Scenario: No watcher and no probe target

- **WHEN** a vault has no watcher, its machine-local state folder lies on another volume, and corpus reads arrive
- **THEN** the cache stays `unproven` and reads list every folder as today
- **AND** the cache never serves, even after whole comparisons that see owned folders change with their keys moved

### Requirement: A read writes no cache state on the request thread

A corpus read SHALL NOT change the cache's state or write its status record on the request thread. A mismatch that a read's own listing finds SHALL go to a background thread, which changes the state and writes the record.

#### Scenario: A read in unproven finds a mismatch

- **WHEN** a corpus read in `unproven` lists an owned folder whose names changed while its key did not move
- **THEN** the read returns today's walk without waiting on a state write
- **AND** a background thread turns the cache `off` and writes the record

### Requirement: Only a server process probes

Each long-lived server process on the vault, the HTTP serving runtime or a stdio server, SHALL run its own startup probe, on a background thread, off the request path, in a probe subfolder of its own. A CLI process SHALL NOT probe.

#### Scenario: Requests do not wait for the probe

- **WHEN** the service starts on a store-mode vault and a request arrives while the probe runs
- **THEN** the request reads with the cache `unproven` and lists every folder as today

### Requirement: The existing users of the listing cache obey its off state

The full listings that the artifact census and `vault_listing` read SHALL obey the same guard as the corpus listings. They SHALL serve cached listings in `unproven` and `on`, as today, and SHALL list every folder in `off`.

#### Scenario: The egress census on a frozen filesystem

- **WHEN** the cache is `off` for a vault
- **THEN** the artifact census and `vault_listing` list every folder and keep their output

### Requirement: A comparison turns the listing cache off on a mismatch

A comparison SHALL find a mismatch when the digest of an owned folder's names differs from its corpus entry's digest while its stats before and after the listing equal the cached key, the cached listing is not racy, and its modification and change times are older than the racy window. On any mismatch the cache SHALL turn `off` for that vault and record the mismatch, and every read SHALL list every folder as today. In `off` and `disabled`, a read SHALL neither fill nor compare corpus entries.

#### Scenario: The sweep finds a frozen folder

- **WHEN** an owned folder gains an entry without its modification time moving, and the periodic sweep lists it
- **THEN** the comparison finds a mismatch and the cache turns `off` for that vault
- **AND** the next corpus read lists the new entry

#### Scenario: No probe target

- **WHEN** the vault's machine-local state folder lies on another volume
- **THEN** the cache stays `unproven`, reads list every folder as today, and the cache never serves

#### Scenario: A process without a sweep still compares

- **WHEN** no sweep has compared within one reconcile interval in a server process, the cache is `on`, and corpus reads used it since the last comparison
- **THEN** a child process lists every owned folder and returns each folder's stats and name digest, and the cross-process parts of the ownership key
- **AND** the server process compares them with its entries off the request thread, and runs no reconcile walk itself
- **AND** a read whose lease has lapsed lists as today until the comparison completes

### Requirement: A comparison reads corpus name digests only

A comparison SHALL compare corpus entries only, by the digest of each owned folder's names, and SHALL NOT compare a full listing.

#### Scenario: A dangling symlinked file is no mismatch

- **WHEN** the target of a symlinked file in an owned folder disappears and the folder's key does not move
- **THEN** no comparison finds a mismatch, because no comparison reads a full listing

### Requirement: Every server process honours the vault's mismatch record

The mismatch record SHALL be its own `store_meta` key, written in one transaction off the request thread, and no write of a process's state SHALL replace it. Every server process SHALL read the record at start, before a probe turns its cache `on`, before each lease and on each served read, and SHALL turn its cache `off` while the record exists. When two server processes disagree, the record SHALL win.

#### Scenario: Two server processes disagree

- **WHEN** an HTTP runtime and a stdio server serve one vault, the stdio server finds a mismatch and writes the record, and the HTTP runtime's own comparisons found none
- **THEN** the HTTP runtime's next corpus read lists as today and its cache turns `off`
- **AND** no later write of either process removes the record

### Requirement: A mismatch record keeps the cache off

A later process SHALL honour a mismatch record: neither a passing probe nor a whole comparison SHALL turn the cache on while the record exists. Only the rollback setting's reset, or a probe that passes while the vault root's device differs from the one that the record holds, SHALL clear the record. A change of the vault root's device alone SHALL NOT clear it.

#### Scenario: A whole comparison does not clear a mismatch record

- **WHEN** a mismatch record exists for a vault and a later whole comparison finds no mismatch
- **THEN** the cache stays `off` until the rollback reset, or until the vault lies on another volume that passes the probe

#### Scenario: A remount does not clear a mismatch record

- **WHEN** a mismatch record exists for a vault on a network, FUSE or USB mount, and a remount or a replug gives the vault root a new device number
- **THEN** no probe runs, because the state folder lies on another volume
- **AND** the cache stays `off` until the rollback reset

### Requirement: A served read has today's freshness and every other read walks

A corpus read SHALL serve from the listing cache only when the probe passed on the vault's own device in its process and a whole comparison that found no mismatch completed within the last reconcile interval. Even then it SHALL serve a folder only when the device in that folder's key equals the probed device, and SHALL list any other folder. Every other corpus read SHALL list every owned folder as today. A read that lists as today and reaches every owned folder SHALL count as a whole comparison.

#### Scenario: A vault on a network or FUSE mount never serves

- **WHEN** the vault's machine-local state folder lies on another volume, and a change made on another machine adds an entry to an owned folder without moving its times
- **THEN** every corpus read lists every owned folder as today
- **AND** the next corpus read returns the new entry

#### Scenario: A folder on another mounted filesystem is listed on every read

- **WHEN** the cache is `on` and an owned folder is the mount point of another filesystem whose device differs from the probed device
- **AND** a change on that filesystem adds an entry without moving the folder's times
- **THEN** the next corpus read lists that folder and returns the new entry
- **AND** the read serves the other owned folders from the cache

#### Scenario: The first read after an idle gap walks

- **WHEN** the cache is `on` and no whole comparison completed within the last reconcile interval
- **THEN** the next corpus read lists every owned folder as today and returns the current entries
- **AND** when that read reached every owned folder and found no mismatch, it renews the lease and the read after it serves from the cache

### Requirement: The sweep's owned walk feeds the cache's comparison

The sweep's owned walk SHALL hand each owned folder's listing to the listing cache's comparison when one is given. The importer's judgements, rows and report SHALL NOT change.

#### Scenario: The importer is unchanged

- **WHEN** a sweep runs with the cache's comparison on a vault with dot-named folders, conflict copies, reserved families and collection layers
- **THEN** the importer's report and rows equal those of a sweep without the comparison

### Requirement: Store status says each process's listing cache state

Each server process SHALL report its own listing cache in its own store status, from memory: the state and reason, the probe's outcome, the last whole comparison and whether the lease holds, the entries held, whether the cap is reached, the hits and misses, and the as-of time of the status call. No process SHALL write its cache state or counts to `store_meta`. Each value SHALL show as unknown before its first measurement, never as 0.

#### Scenario: Status after a mismatch

- **WHEN** the cache turned `off` after a mismatch
- **THEN** the store status of the process that found it shows `off`, the mismatch as its reason, and the time of the mismatch

#### Scenario: Two server processes report their own state

- **WHEN** an HTTP runtime and a stdio server serve one vault
- **THEN** each one's store status shows its own state, hits and misses, with the time of the status call
- **AND** neither shows the other's counts

#### Scenario: Status at the cap

- **WHEN** a vault's cache has reached its cap
- **THEN** that process's store status shows "cap reached" with its as-of time

#### Scenario: Status before any measurement

- **WHEN** a server process answers store status before its probe or first comparison
- **THEN** it shows each unmeasured value as unknown

### Requirement: Store status shows the mismatch record in every process

Store status SHALL show the vault's mismatch record, or that none exists, in every process. A status command SHALL NOT report its own process's cache as the vault's state.

#### Scenario: Status after a mismatch in another process

- **WHEN** a server process wrote the mismatch record and another process runs store status
- **THEN** that status shows the record with its time

#### Scenario: Status from the CLI

- **WHEN** a CLI process runs store status
- **THEN** it shows the mismatch record, or that none exists
- **AND** it states that the CLI's own reads take no cache and that each server process reports its own cache state
