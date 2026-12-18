## ADDED Requirements

### Requirement: An edit of text that is not on the page is refused at the call while nothing is open

An `edit_memory` save SHALL match its `old_string` against the page before it waits for the vault boundary. While the intake holds no open save, a save whose `old_string` is not on the page, or is on it more than once without `replace_all`, SHALL get the commit's `STRING_NOT_FOUND` or `AMBIGUOUS_MATCH` at the call, with a kept reference. Behind an open save the edit SHALL queue, because that save may add the text, and the replay gives the refusal.

#### Scenario: An edit of text that is not on the page is refused at once

- **WHEN** the boundary is busy and the intake holds no open save
- **AND** an owner sends an `edit_memory` save whose `old_string` is not on the page
- **THEN** the call returns `STRING_NOT_FOUND` with a kept reference
- **AND** the intake queues nothing for it

#### Scenario: An edit whose text occurs twice is refused at once

- **WHEN** the boundary is busy and the intake holds no open save
- **AND** an owner sends an `edit_memory` save without `replace_all` whose `old_string` occurs twice on the page
- **THEN** the call returns `AMBIGUOUS_MATCH` with the same message and remediation that the commit gives

#### Scenario: An open save leaves the refusal to the replay

- **WHEN** the intake holds an open save
- **AND** an owner sends an `edit_memory` save whose `old_string` is not on the page now
- **THEN** the save queues behind the open save
- **AND** its replay gives `STRING_NOT_FOUND` only if the page still lacks the text

### Requirement: The edit preview and the edit commit give one match refusal

The edit preview and the edit commit SHALL take `STRING_NOT_FOUND` and `AMBIGUOUS_MATCH` from one helper, so both give the same code, message and remediation. A preview that the caller asked for SHALL still report the match count, and SHALL carry the refusal that the commit would give. A refused covered save SHALL be kept, as every refused covered save is kept.

#### Scenario: A requested preview still reports the count

- **WHEN** an agent previews an edit whose `old_string` is not on the page
- **THEN** the preview reports a match count of 0
- **AND** it carries the `STRING_NOT_FOUND` refusal that the commit would give

### Requirement: A taken Evidence filename is refused at the call while nothing is open

A `preserve_evidence` save whose filename the vault already holds SHALL get the commit's `ARTIFACT_EXISTS`, with its message, `missing: ['filename']` and a kept reference, at the call. The check SHALL refuse only when the duplicate index answers that no Evidence page that the caller can read holds the same text, and only while no other save is open, accepted since its mark or in flight. In every other case the save SHALL queue, and its replay reuses the stored page or gives the refusal.

#### Scenario: A new text under a taken Evidence filename is refused at once

- **WHEN** the boundary is busy and the intake holds no open save
- **AND** an owner sends a `preserve_evidence` save whose filename the vault already holds, with a text that no Evidence page holds
- **THEN** the call returns `ARTIFACT_EXISTS` with the commit's message, `missing: ['filename']` and a kept reference
- **AND** the intake queues nothing for it

#### Scenario: The same text under a taken Evidence filename queues

- **WHEN** the boundary is busy and the intake holds no open save
- **AND** an owner sends a `preserve_evidence` save whose filename and text match a stored Evidence page
- **THEN** the save queues and its replay applies it

#### Scenario: An open save leaves the taken filename to the replay

- **WHEN** the intake holds an open save
- **AND** an owner sends a `preserve_evidence` save with a taken filename and a new text
- **THEN** the save queues behind the open save

### Requirement: An edit of a Source page is refused at the call

An `observe_memory` or `edit_memory` save that names a page under Sources/ or Evidence/ by the path of a file that the vault holds SHALL get the commit's `INVALID_EDIT`, with its message and a kept reference, at the call. The check SHALL apply whatever the intake holds, because no save makes such a page editable. An observation by `unit_ref`, an edit of a take row or a frontmatter field, and a check whose read fails or runs past its budget SHALL keep the refusal at the commit.

#### Scenario: An edit of a Source page behind the queue is refused at once

- **WHEN** the intake holds an open save
- **AND** an owner sends an `observe_memory` or `edit_memory` save that names a page under Sources/ by its file path
- **THEN** the call returns `INVALID_EDIT` with the commit's message and a kept reference
- **AND** the intake queues only the earlier save

### Requirement: A generic relation line is refused at the call

A `remember` save whose `## Relations` section names a generic relation, and an `observe_memory` add with a `kind` whose `relations` name one, SHALL get `GENERIC_RELATION_REFUSED` at the call, with a kept reference. The check SHALL read no corpus. It SHALL refuse only for a live note that is not an entity and whose text authors no other relation line, and only while no save that may change a declaration or set a frontmatter field is open, accepted since its mark or in flight.

#### Scenario: A store-mode observation whose generic relation names a missing page is refused as generic

- **GIVEN** a store-mode vault, where the commit of an `observe_memory` add refuses a relation target that it cannot resolve before it checks the relation
- **WHEN** an owner sends such an add with a `kind` whose `relations` name the generic relation to a page that does not exist
- **THEN** the call returns `GENERIC_RELATION_REFUSED`, where the commit would refuse the missing target with another code
- **AND** the check refuses no save that would land, because the commit refuses it too

#### Scenario: A note that names the generic relation is refused at once

- **WHEN** the intake holds an open save that changes no declaration, and no corpus is resident
- **AND** an owner sends a `remember` save whose `## Relations` section names the generic relation
- **THEN** the call returns `GENERIC_RELATION_REFUSED` with the commit's message and a kept reference
- **AND** the intake queues only the earlier save

#### Scenario: An observation that names the generic relation is refused at once

- **WHEN** the intake holds an open save that changes no declaration
- **AND** an owner sends an `observe_memory` add with a `kind` to a live note, named by its file path, whose `relations` name the generic relation
- **THEN** the call returns `GENERIC_RELATION_REFUSED` with the commit's message and a kept reference

### Requirement: A note in a vault with a private instance leaves the generic relation to its commit

The generic relation check of a `remember` save SHALL run only in a vault that assigns no private vocabulary instance. The commit reads the note's own instance, where a saved alias can shadow the generic spelling.

#### Scenario: A private alias of the generic spelling is left to the commit

- **GIVEN** a vault whose private vocabulary instance saves the generic spelling as an alias of a specific relation
- **WHEN** an owner sends a `remember` save in that instance whose `## Relations` section uses that spelling
- **THEN** the call refuses nothing for the relation line
- **AND** the commit accepts the note

### Requirement: A failure stops being announced a week after it failed

The save notice SHALL stop counting and naming a failed or kept save seven days after it failed, and a count that leaves saves out SHALL say "in the last 7 days". The `unsettled_writes` block SHALL follow the same rule. Only the announcement ends: the save's row, input and review entry stay. A save whose outcome is unknown SHALL stay in the notice. When the notice's bounded read does not reach every save of the registration, it SHALL retire none.

#### Scenario: A failure a week old is no longer announced

- **WHEN** a login's save failed eight days ago and another failed two days ago
- **THEN** the login's next owner reply counts and names only the newer one

#### Scenario: A retired failure stays in review

- **WHEN** the notice has stopped announcing a failed save
- **THEN** the save is still listed in review with its input kept
- **AND** the owner can redeem or dismiss it

#### Scenario: A failure leaves the notice without a store change

- **WHEN** a failed save turns seven days old while no save is written
- **THEN** the next owner reply no longer counts or names it

#### Scenario: A count that leaves out retired saves says so

- **WHEN** a login holds one failed save two days old and one eight days old
- **THEN** the notice reads "1 save failed in the last 7 days; see review."

#### Scenario: A backlog beyond the read retires nothing

- **WHEN** one scope of a registration holds more failed saves than the notice's bounded read covers, all older than seven days
- **AND** another scope of the registration holds one failed save two days old and one eight days old
- **THEN** the notice counts every one of them and carries no "in the last 7 days"

#### Scenario: An unconfirmed save is never retired

- **WHEN** a save whose outcome is unknown failed thirty days ago
- **THEN** the notice still counts it as not confirmed

### Requirement: The unsettled list leaves out what the notice retires

A save or recall reply's `unsettled_writes` block SHALL leave out of its saves, counts and summary each failed or kept save that the save notice retires for the caller's registration, unless the login holds receipts under an older access identifier outside the scope index. When it leaves saves out beside ones it names, its summary SHALL end "Older failed saves are left out of this list; they stay in review." A block that leaves nothing out is unchanged.

#### Scenario: An old failure leaves the list

- **WHEN** a login's kept save failed eight days ago and another failed six days ago
- **THEN** its next save reply's `unsettled_writes` lists and counts only the newer one
- **AND** its `user_summary` names only the newer one and ends with the sentence about older ones

#### Scenario: A list of old saves alone goes quiet

- **WHEN** every failed and kept save of a login failed over seven days ago
- **THEN** its save replies carry no `unsettled_writes` block for them
- **AND** each save is still in review

#### Scenario: An unconfirmed save stays listed

- **WHEN** a save whose outcome is unknown failed thirty days ago
- **THEN** `unsettled_writes` still lists it as not confirmed

#### Scenario: A registration that retires nothing lists everything

- **WHEN** the notice's bounded read cannot reach every save of a registration
- **THEN** each login's `unsettled_writes` lists its saves of every age, with no sentence about older ones

## MODIFIED Requirements

### Requirement: A save its arguments condemn is refused, not queued

Before accepting a save, the server SHALL apply its argument checks: compact observation metadata and arguments, a recap's validation, and the `record_memory` and `plan_memory` argument rules. A refused save SHALL get its refusal at once and be kept, not queued, even when the egress filter faults. Vault-state refusals SHALL stay at the replay, except the declared value, untyped-link, generic relation line, taken Evidence filename and Source page refusals and the snapshot checks where they run.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose rendered body passes the body bound
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused recap as a `kept` row

#### Scenario: A long recap behind the queue queues

- **WHEN** an owner sends an `episode_memory` record whose items are longer than the earlier per-line caps and whose body fits the body bound
- **AND** earlier saves are still queued
- **THEN** the recap queues behind them and lands in full

#### Scenario: An observation with an invalid canonical argument behind the queue is refused at once

- **WHEN** an owner sends an `observe_memory` add or insert whose category, tags, context, relation shape, `as_of`, `until`, `check_by` or date order its commit refuses, whatever `kind` or `verdict` it states
- **AND** earlier saves are still queued
- **THEN** the call returns the refusal that the commit gives that argument, with a kept reference
- **AND** the intake queues only the earlier saves
- **AND** of the relation refusals that the registry or the vault mode decides, only the generic relation line check runs at the call, and the others come at the replay

#### Scenario: An observation that its commit accepts is never refused at the call

- **WHEN** an owner sends an `observe_memory` add with a `kind`, a `verdict`, tags, a context and dates that its commit accepts
- **THEN** the argument check before queueing refuses nothing
- **AND** the commit lands the add

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** the synchronous answer is off, or the save is heavy work, or early receipts mode is on
- **AND** an owner sends an edit of a page that a queued save will create, and that save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: With the synchronous answer on, an edit of a page that an in-flight save creates runs on its own

- **WHEN** the synchronous answer is on and an interactive save that will create a page is still in flight
- **AND** an owner sends an interactive edit of that page
- **THEN** the edit runs and, while the page is absent, gets its own missing-page refusal with its input kept

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

### Requirement: An accepted save has a durable receipt before dispatch

The service SHALL persist a covered save and its resume inputs before it reports the save accepted. With the synchronous answer on, an interactive save answers within the budget instead. Heavy work and early receipts mode SHALL return a pollable reference. A Source batch file SHALL stay outside acceptance until the service can retain it. For an accepted save, a vault-state refusal SHALL come from the replay, except the declared value, untyped-link, generic relation line, taken Evidence filename and Source page refusals and the snapshot checks where they run.

#### Scenario: The store cannot take an interactive write

- **WHEN** the synchronous answer is on, the collection store is occupied and an interactive covered save passes admission
- **THEN** the call answers applied, refused or busy within the answer budget
- **AND** the intake holds no queued row for it

#### Scenario: The store cannot take heavy work

- **WHEN** the collection store is occupied and the save is explicit heavy work, or early receipts mode is on
- **THEN** the service returns its accepted reference without waiting for the store
- **AND** checking the reference reports the accepted state without claiming a canonical write

#### Scenario: A write needs an original that the service cannot retain

- **WHEN** a save has no file that the service can retain and resume
- **THEN** the service gives the specific input refusal and issues no receipt

#### Scenario: The service can keep only part of an attached Source batch

- **WHEN** some attachments cannot be acquired and other attachments have durable custody
- **THEN** the receipt covers the files in durable custody
- **AND** the receipt keeps the other files' specific acquisition refusals
- **AND** once the drainer applies the batch, the receipt settles failed with `SAVE_INCOMPLETE`, names each file that it could not fetch in its file outcomes and in `unapplied`, and stays in `unsettled_writes` until the owner dismisses it

#### Scenario: A save its arguments condemn is not accepted

- **WHEN** a covered save carries an input that a check of the request alone refuses, such as a Source `custody_only` value that is not a boolean
- **THEN** the service returns that refusal at once, with the same code and remediation that commit would give
- **AND** it issues no receipt

#### Scenario: A refusal that reads vault state comes from the replay

- **WHEN** a covered Source save names a sensitivity class that the vault declares only after the save is accepted
- **THEN** the service accepts the save and returns its reference without reading the vault's classes
- **AND** the replay applies the save with that class
- **AND** a class that the vault still does not declare at the replay settles the receipt as failed with the command's own refusal

### Requirement: Every owner reply carries a save notice

An owner command's reply object from the serving process SHALL carry `save_notice` for unresolved saves that failed within seven days (see "A failure stops being announced a week after it failed"), a full kept cap or unreadable counts. Closed schemas, MCP replies with a separate text projection, authorization refusals before dispatch and exact receipt replies SHALL keep their wire shape. It SHALL count its registration's saves only, unknown outcomes apart, record no delivery and name saves only as `name-every-failed-save` says. Delegated sessions, stdio, CLI and disabled Cloud get none.

#### Scenario: A read carries the notice

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **AND** the login has a connector restriction
- **THEN** that login's next `search_memory` reply carries "1 save failed; see review."
- **AND** the notice names no title, reference or argument

#### Scenario: An unrestricted login's read names its failed save

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **AND** the login has no connector restriction
- **THEN** that login's next `search_memory` reply carries the count line and names the failed save

#### Scenario: Another registration's failure stays off a read

- **WHEN** a save of one client registration failed
- **AND** a login of another client registration of the owner searches
- **THEN** its reply carries no `save_notice` for that save

#### Scenario: Saves not confirmed are counted apart

- **WHEN** a scope holds two failed rows and one row marked outcome unknown
- **THEN** each eligible owner reply carries "2 saves failed, 1 save not confirmed; see review."

#### Scenario: A reply that does not arrive loses no notice

- **WHEN** a reply that carries the notice times out before it reaches the caller
- **THEN** the caller's next reply carries the same notice

#### Scenario: Failed rows from an earlier release count

- **WHEN** a scope holds three failed rows written by an earlier release, each failed within seven days
- **THEN** each eligible owner reply carries "3 saves failed; see review." until the owner dismisses them or they pass seven days

### Requirement: A failed save is named on its sender's next owner reply

After its count line, the `save_notice` of every owner reply, read or write, SHALL name up to five failed saves of the caller's client registration, newest first. Each save's reference, code, tool and refusal text SHALL appear only in one diagnostics line. A later sign-in of the registration SHALL be told only while it has no connector restriction. Another registration's failed saves SHALL stay out of the notice and `user_summary`; their count stays in a save or recall reply's diagnostics.

#### Scenario: A failed save is named until it is cleared

- **WHEN** a login's save fails with a public refusal
- **THEN** every owner reply to that login carries a line that names the note, says it was not saved, and quotes the public remediation
- **AND** a diagnostics line carries the reference, the code, the tool and the refusal's words, and no named line does
- **AND** the lines go when the owner dismisses the save

#### Scenario: A read after a failed save names it

- **WHEN** a login's queued save is refused for its value and ends failed
- **AND** the login's next call is a search
- **THEN** the search reply names the failed save, says it was not saved and quotes the public remediation

#### Scenario: A later sign-in of the same client is told

- **WHEN** a client signs in again after a save of its earlier login failed
- **THEN** the new login's next owner reply names that save

#### Scenario: A registration with a connector restriction sees the count

- **WHEN** the later sign-in has a connector restriction
- **THEN** its notice holds the count line alone

#### Scenario: Another client's reply counts the failure only in its diagnostics

- **WHEN** a second client registration's login gets a save or recall reply after the first client's save failed
- **THEN** its `save_notice` and its `user_summary` neither count nor name the save
- **AND** the diagnostics part of its `unsettled_writes` counts one failed save of another login, as today, with no title or reference

#### Scenario: A queued save is never named

- **WHEN** a save is queued and then applies
- **THEN** no notice names it at any time

#### Scenario: More than five failures are counted

- **WHEN** the registration holds seven failed saves
- **THEN** the notice names the newest five and says "And 2 more; see review."
