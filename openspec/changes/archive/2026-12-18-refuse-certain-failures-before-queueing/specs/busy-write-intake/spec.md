## MODIFIED Requirements

### Requirement: A save its arguments condemn is refused, not queued

Before the intake accepts a save, the server SHALL apply its argument-only checks: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A save that one of them refuses SHALL get that refusal at once and SHALL NOT be queued, also when the terminal egress filter faults. A refusal that reads vault state SHALL stay at the replay, except the refusals that the requirements below define.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose decided item exceeds its size cap
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE`
- **AND** the intake holds only the earlier saves

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** an owner sends an edit of a page that a queued save will create
- **AND** that queued save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake holds only the earlier saves

### Requirement: A Records value its declared fields refuse is refused before queueing

Before queueing a `record_memory` append or update, the service SHALL check values against declared types, formats, enums and nested rules. It SHALL refuse only if the route is open and the writer would refuse that value first. In a store collection, an unrelated open save SHALL NOT hide a refusal the declaration decides. Any open or newly accepted save SHALL queue an edit whose refusal depends on its row. Undeclared names and required fields SHALL be checked only where the snapshot checks run.

#### Scenario: An undeclared Records value behind the queue is refused at once

- **WHEN** an owner sends a `record_memory` append whose value lies outside a field's declared enum
- **AND** the normal route is open and the writer would refuse that value first
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `SCHEMA_ENUM`
- **AND** the intake holds only the earlier saves

#### Scenario: A stale Records edit keeps its guard refusal

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and a stale row or container guard
- **THEN** the update is queued
- **AND** the replay returns the same stale guard refusal as a direct update

#### Scenario: An unrelated open save does not hide an undeclared value

- **WHEN** an owner sends a busy `record_memory` update with current guards and a value that the declaration refuses for any row
- **AND** an open save adds another row to that collection
- **THEN** the update gets that refusal at once
- **AND** the intake holds only the earlier save

#### Scenario: An earlier save can change the guards of a Records edit

- **WHEN** an owner sends a busy `record_memory` update that the writer would refuse first for its row or container guard
- **AND** another save is open at the queue mark or enters the intake during the value check
- **THEN** the update queues and the writer checks its guards after the earlier save

## ADDED Requirements

### Requirement: A save whose target or source does not exist is refused before queueing

Before a save queues, the intake SHALL refuse an `observe_memory` or `replace_memory` save whose page, a `record_memory` or `plan_memory` save whose collection title, or a `remember` or `edit_memory` save whose cited source does not exist, with its commit's code. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may supply what is missing. A spent budget, a cold index or an unreadable queue SHALL queue the save.

#### Scenario: A mistyped page behind an unrelated queued note is refused

- **WHEN** a queued `remember` will create a page whose title and file name differ from the name that a busy `observe_memory` sends
- **AND** no page has that name
- **THEN** the observation gets `NOT_FOUND` with the closest titles, or the step that finds or creates the page
- **AND** the intake holds only the earlier save

#### Scenario: An observation names a queued note by the file name it will get

- **WHEN** a queued `remember` will create a page
- **AND** a busy `observe_memory` names that page by its title or by the file name that its title or slug gives it
- **THEN** the observation queues and lands on the page after the note

#### Scenario: A queued save may add the cited source

- **WHEN** a busy `remember` cites a source that does not exist
- **AND** a save that may add a page is open
- **THEN** the note queues and its replay judges the citation

#### Scenario: A mistyped collection title behind a queued note is refused

- **WHEN** a busy `record_memory` append names a collection title that no collection has
- **AND** no open save may give a collection that title
- **THEN** the append gets the commit's refusal at once

### Requirement: An observation that its page's type or the registry refuses is refused before queueing

Before an `observe_memory` save queues, the intake SHALL refuse a kind or relation that the registry does not admit for the page, and a change of a profile page sent without its preview, with the commit's code. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may set a frontmatter field or make the sent title or file name mean another page. A refusal that read a target unit SHALL stay at the replay.

#### Scenario: An unknown kind behind an unrelated save is refused

- **WHEN** a busy `observe_memory` states a kind that the registry does not hold
- **AND** the open saves are observations
- **THEN** the call gets `UNSUPPORTED_SEMANTIC_KIND` and nothing queues for it

#### Scenario: A queued replacement may move the title

- **WHEN** a busy `observe_memory` names a page by its title
- **AND** a `replace_memory` save is open
- **THEN** the observation queues and its replay judges the page that the title then names

#### Scenario: A queued edit may change the page's type

- **WHEN** a queued `edit_memory` sets the type of a profile page to an ordinary type
- **AND** a busy `observe_memory` adds a line to that page without a preview
- **THEN** the observation queues and lands after the edit

### Requirement: A write that cannot queue answers busy after the intake wait

A client write that the intake does not queue SHALL wait for the collection store no longer than the intake wait, then answer busy with nothing written. Once a write of the same request has committed, its later writes SHALL keep the mutation timeout, so that a busy answer never leaves a request half applied. The replay of a queued save and a redeem SHALL keep their own waits, and a zero intake wait SHALL leave every wait unchanged.

#### Scenario: Long store work holds the thread

- **WHEN** store work holds the collection store longer than the intake wait
- **AND** a client sends a write that the intake does not queue
- **THEN** the write answers busy after the intake wait and commits nothing

#### Scenario: A request that has committed keeps its wait

- **WHEN** the first write of a request has committed and its second write finds the store busy
- **THEN** the second write waits up to the mutation timeout
