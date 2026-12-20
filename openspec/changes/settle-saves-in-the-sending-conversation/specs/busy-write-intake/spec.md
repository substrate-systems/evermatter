## MODIFIED Requirements

### Requirement: A failed save is named on its sender's next owner reply

After its count line, the `save_notice` of an owner reply, read or write, SHALL name up to five failed saves of the caller's client registration, newest first, for 15 minutes after each failure is recorded and on the reply to any call that resends or settles that save. Each save's reference, code, tool and refusal text SHALL appear only in one diagnostics line. After that window, every owner reply SHALL carry one count line with the `list_review_items` route and no title, reference, diagnostics or instruction to tell the person. When a counted save can be gathered, that line SHALL also carry the gather offer: one sentence that at wrap-up the agent prepares one dismissal for the handled saves, from the one constant that the gather line uses. Inside the window the dismissal offer SHALL go with the names. The window SHALL change only what a reply names, never what clears a failure: "A named failure clears only by its own call, a redeem, a settlement or the person" decides that. A failed save SHALL stay counted and listed by `list_review_items` until then. A later sign-in of the registration SHALL be told only while it has no connector restriction. Another registration's failed saves SHALL stay out of the notice and `user_summary`; their count stays in a save or recall reply's diagnostics. The window SHALL be read once from an environment variable, 15 minutes when it is unset; no owner setting SHALL expose it.

#### Scenario: A failed save is named inside its window

- **WHEN** a login's save fails with a public refusal
- **THEN** every owner reply in the next 15 minutes carries a line that names the note, says it was not saved, and quotes the public remediation
- **AND** a diagnostics line carries the reference, the code, the tool and the refusal's words, and no named line does
- **AND** the lines go when the owner dismisses the save

#### Scenario: A read inside the window names the failure

- **WHEN** a login's queued save is refused for its value and ends failed
- **AND** the login's next call, inside the window, is a search
- **THEN** the search reply names the failed save, says it was not saved and quotes the public remediation

#### Scenario: After the window the notice is one count line

- **WHEN** 15 minutes have passed since a save failed and the owner has not dismissed it
- **THEN** every owner reply carries one count line with the `list_review_items` route
- **AND** it carries no title, reference, diagnostics or instruction to tell the person
- **AND** the failure is still cleared only by the means that "A named failure clears only by its own call, a redeem, a settlement or the person" lists

#### Scenario: A corrected save leaves the failed one counted with the gather offer

- **WHEN** the window has passed and a queued update ended failed and the agent has sent a corrected update that applies
- **THEN** every owner reply carries the count, the `list_review_items` route and the gather offer
- **AND** the failed update stays counted until it is dismissed or settled

#### Scenario: The window length can be shortened

- **WHEN** the environment variable names a shorter window and a save fails
- **THEN** replies name the save only for that shorter time and then carry the count line

#### Scenario: A resend names the failure after the window

- **WHEN** the window has passed and the sender sends the same call again, so that it receives the failed receipt
- **THEN** that reply names the failed save in full

#### Scenario: A settle call's reply names the save

- **WHEN** the window has passed and a call settles the failed save
- **THEN** its reply names that save

#### Scenario: A failure outlives its conversation

- **WHEN** the conversation that sent a failed save has ended and the window has passed
- **THEN** `list_review_items` names the save with its reason
- **AND** the count line stays until the owner dismisses or settles it

#### Scenario: A later sign-in of the same client is told

- **WHEN** a client signs in again after a save of its earlier login failed
- **THEN** the new login's next owner reply names that save inside the window and carries the count line after it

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

- **WHEN** the registration holds seven failed saves inside their windows
- **THEN** the notice names the newest five and says "And 2 more; see review."

### Requirement: A Records value its declared fields refuse is refused before queueing

Before a `record_memory` append or update runs, the service SHALL check values against declared types, formats, enums and nested rules, refusing only if the route is open and the writer would refuse first. An unrelated open save SHALL NOT hide that refusal. An edit refused for its row SHALL go to the writer. An append to a file-backed collection with a readable declaration SHALL be refused for an undeclared field without `new_fields` or a missing required field. A refusal SHALL keep the save.

#### Scenario: An undeclared Records value behind the queue is refused at once

- **WHEN** an owner sends a `record_memory` append whose value lies outside a field's declared enum
- **AND** the normal route is open and the writer would refuse that value first
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `SCHEMA_ENUM` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

#### Scenario: A stale Records edit keeps its guard refusal

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and a stale row or container guard
- **THEN** the update is left to the writer
- **AND** the writer returns the same stale guard refusal as a direct update

#### Scenario: An unrelated open save does not hide an undeclared value

- **WHEN** an owner sends a busy `record_memory` update with current guards and a value that the declaration refuses for any row
- **AND** an open save adds another row to that collection
- **THEN** the update gets that refusal at once with a kept reference

#### Scenario: An earlier save can change the guards of a Records edit

- **WHEN** an owner sends a busy `record_memory` update that the writer would refuse first for its row or container guard
- **AND** another save is open at the queue mark or enters the intake during the value check
- **THEN** the update is left to the writer, which checks its guards after the earlier save

#### Scenario: An append with an undeclared field is refused at once

- **WHEN** an owner sends an `add_record` append to a file-backed collection with a field that its declaration lacks and no `new_fields` for it
- **THEN** the call is refused naming the field, with a kept reference
- **AND** the save is not queued as accepted

#### Scenario: An append with a missing required field is refused at once

- **WHEN** an owner sends an `add_record` append to a file-backed collection without a required field
- **THEN** the call is refused naming the field, with a kept reference

#### Scenario: A partial update is not refused for a missing required field

- **WHEN** an owner sends an `edit_record` update whose `changes` omit a required field
- **THEN** the call is not refused for that field

#### Scenario: A field that a queued save adds is not refused

- **WHEN** an open save adds a field through `new_fields` or a revise
- **AND** an owner sends an `add_record` append that sets that field
- **THEN** the append is not refused for that field
