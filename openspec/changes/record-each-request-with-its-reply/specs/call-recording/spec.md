# call-recording Specification Delta

## ADDED Requirements

### Requirement: Only the owner switches the recording on, on purpose

The recording SHALL be off everywhere until the vault's owner switches it on in the owner page. The page SHALL first show a warning that says what is recorded, where it lies, who can read it, how long it is kept and how to delete it. Only a second, separate confirmation SHALL switch it on. A confirmation SHALL be accepted once, and at most five minutes after its warning.

#### Scenario: The owner confirms the warning

- **WHEN** the signed-in owner opens the switch, reads the warning and confirms it within five minutes
- **THEN** the recording is on
- **AND** the owner page shows that it is on, since when, and when it ends

#### Scenario: One step is not enough

- **WHEN** a request asks to switch the recording on without a confirmation that belongs to a shown warning
- **THEN** the recording stays off
- **AND** the reply holds the warning

#### Scenario: An old or used confirmation

- **WHEN** a confirmation is sent a second time, or more than five minutes after its warning
- **THEN** the recording's state does not change

### Requirement: A connected client can neither switch nor read the recording

No tool that a connected client can call SHALL switch, read or list the recording. A token that was issued to a connected client, or that was derived from the owner's key for one purpose, SHALL NOT be accepted for it. On the owner's own machine a process that runs as the owner can change the setting, and the warning SHALL say so.

#### Scenario: A connected agent tries

- **WHEN** a connected client sends its own token to the address that switches or reads the recording
- **THEN** the request is refused
- **AND** the tool list of that client names no such tool

### Requirement: The recording ends by itself

A recording SHALL end seven days after it was switched on, unless the owner ends it earlier. Its records SHALL be deleted seven days after it ended. While it is on, the owner page SHALL show that. A restart, an upgrade or a clock that moves back SHALL NOT extend it.

#### Scenario: Seven days pass

- **WHEN** a recording was switched on seven days ago and the service was restarted in between
- **THEN** new calls are no longer recorded
- **AND** the owner page shows when it ended and when its records will be deleted

#### Scenario: The service was off when the time ran out

- **WHEN** the service starts after the day on which records were to be deleted
- **THEN** those records are deleted before the recording can be read

### Requirement: A recording without an end is an exception

On an owner's own machine, the owner MAY choose a recording without an end. Each of its records SHALL be deleted 30 days after it was made. In a cell this choice SHALL exist only where that cell's own configuration allows it, and that configuration SHALL be off by default.

#### Scenario: A month of a recording without an end

- **WHEN** a recording without an end has run for more than 30 days on an owner's machine
- **THEN** it still records
- **AND** it holds no record that is older than 30 days

#### Scenario: A cell that does not allow a recording without an end

- **WHEN** the owner of such a cell asks for a recording without an end
- **THEN** the request is refused, and the reply names the longest time that is allowed

### Requirement: A record holds the request and the reply as they were sent

For each finished call of a tool or a command, the recording SHALL keep the request's body, the reply's body as it left, the status, the times of arrival and of the end of the reply, the client's family, the conversation that the client named, and which program answered. A body above 2 MiB SHALL be kept up to that size, with its full size and a mark.

#### Scenario: A recall over the connector

- **WHEN** a client calls a recall while the recording is on
- **THEN** the record's reply is byte for byte the body that the client received, apart from masked values
- **AND** the record names the client's family and the conversation that the client sent

#### Scenario: A client that names no conversation

- **WHEN** a client sends no name of its conversation
- **THEN** its calls are grouped by sign-in and by pauses between calls
- **AND** the page marks that group as a guess

#### Scenario: A connection that stays open

- **WHEN** a client holds a stream open only to receive messages
- **THEN** no record is made for the stream
- **AND** each call that the client makes beside it has its own record

### Requirement: Credentials and files stay out of the recording

The recording SHALL keep no sign-in traffic and no header outside a closed list. It SHALL keep a file only by its name, size and type. It SHALL mask known forms of passwords, keys and card numbers before it writes. Where a text may hold one at a place that cannot be found, it SHALL mask the whole value. The warning SHALL say that a mask can miss one.

#### Scenario: A password in a saved note

- **WHEN** a call saves a text that holds a password in a known form
- **THEN** the record shows a mask in its place
- **AND** the password is in no file of the recording

#### Scenario: A file is uploaded

- **WHEN** a client uploads a file while the recording is on
- **THEN** the record shows its name, size and type
- **AND** the file's content is in no file of the recording

### Requirement: A call of another person is recorded without its words

Where a vault serves people other than its owner, the recording SHALL keep for their calls only the time, the tool, the status and the size. The same SHALL hold for a call whose sign-in the program could not establish.

#### Scenario: A guest's question

- **WHEN** a person who is not the vault's owner calls a recall while the recording is on
- **THEN** the record holds neither the question nor the reply

### Requirement: A recall's record says what was left out and why

For a recall that the core answered itself, the record SHALL hold each considered candidate: its reference, the places that it competed for, the last stage that it reached (found, matched, ranked, fitted, released) and one reason where it stopped. Matching a candidate to the request and fitting it into the reply's room SHALL be separate stages with separate reasons. At most 2,000 candidates SHALL be kept, with the number of the others.

#### Scenario: Lost in the match

- **WHEN** a saved line was read but its words and its meaning were too far from the request
- **THEN** the record shows it at the stage `found`, with the reason of the match

#### Scenario: Lost in the room

- **WHEN** a saved line fitted the request but the reply had no room left
- **THEN** the record shows it at the stage `ranked`, with the reason of the room
- **AND** the page shows this line apart from those that the match dropped

#### Scenario: Not allowed for this caller

- **WHEN** a candidate was held back because this caller may not receive it
- **THEN** the record shows its reference and that reason, and none of its text

### Requirement: A reason is stated where the decision is made, or shown as unknown

The code that leaves a candidate out SHALL state the reason, from a closed set that recall's own code declares. No later step SHALL infer one. Where no reason is known, the record and the page SHALL say so, and SHALL NOT show an empty list in its place.

#### Scenario: Python answered

- **WHEN** Python answered a recall
- **THEN** the record holds its request and its reply
- **AND** the page says "reasons not recorded"

### Requirement: A loss can be followed from the request to the next action

The owner page SHALL show the calls of one conversation in their order, with the time between them. For a recall it SHALL mark which of the served pages and lines the same conversation opened, changed or cited in a later call. The page SHALL say that Evermatter does not receive the agent's final answer.

#### Scenario: The line was shown and not used

- **WHEN** a recall served a line, and no later call of that conversation named its page
- **THEN** the page shows the line as served, with no later use
- **AND** it does not claim that the agent ignored it

#### Scenario: The line never arrived

- **WHEN** an invented vault holds a row that a question needs, and recall found the row but had no room for it
- **THEN** the page leads in one view from the question to that row, its stage and its reason, and to the call that followed

### Requirement: A call never waits for the recording or fails because of it

The record SHALL be made after the last byte of the reply was handed to the connection. The records that wait to be written SHALL be bounded by number and by size. When a bound is reached, the disk refuses a write or the recording's own code fails, the record SHALL be dropped and the call SHALL be unaffected. While the recording is off, no copy of a request or a reply SHALL be made for it.

#### Scenario: More calls than can be written

- **WHEN** calls arrive faster than the recording can write them
- **THEN** the program's memory for waiting records stays within its bound
- **AND** each dropped call is counted

#### Scenario: The recording is off

- **WHEN** calls are answered while the recording is off
- **THEN** no file of the recording grows

### Requirement: A gap is visible

Each dropped record SHALL be counted by cause. The page SHALL show each gap at its place in time, with the number of missing calls.

#### Scenario: The disk is full

- **WHEN** a write of the recording fails because the disk is full
- **THEN** the caller has already received the same reply as without the recording
- **AND** the page shows a gap with the number of calls and the cause

### Requirement: The words stay in the vault's own private state

The recording SHALL lie only in the state of the vault that it belongs to, outside the vault's folder, readable only by the account that runs the service. Its words SHALL NOT appear in a process log, a metric, an error report, the call ledger, search, recall, an export or any reply to a connected client.

#### Scenario: A phrase that exists once

- **WHEN** a unique phrase is sent in a call to one cell while its recording is on
- **THEN** the phrase is in that cell's recording
- **AND** it is in no other cell, no shared log, no metric, no error report, no backup and no snapshot

#### Scenario: The recording's code stops with an error

- **WHEN** the recording's code fails while it holds a request
- **THEN** the error that is logged names the place in the code and no word of the request

### Requirement: No backup and no snapshot holds the recording

No backup and no snapshot SHALL hold the recording, on an owner's machine or in a cell. In a cell it SHALL lie on storage of its own that neither takes. Until a cell has that storage, the switch SHALL NOT be offered there. A cell that is locked under its owner's key SHALL NOT offer it until that storage is under the same lock.

#### Scenario: A snapshot of a cell with a recording

- **WHEN** a cell's volume is snapshotted and backed up while its recording is on
- **THEN** neither the snapshot nor the backup holds a file of the recording

#### Scenario: A cell without storage of its own

- **WHEN** the owner of a cell without that storage opens the page
- **THEN** the page says that the recording is not available there yet

### Requirement: The owner deletes the recording in one action

One action of the owner SHALL delete every record at once, whether the recording is on or off. Deleted records SHALL be overwritten in the file that held them.

#### Scenario: Delete everything

- **WHEN** the owner deletes the recording
- **THEN** the page shows no record
- **AND** a phrase from a deleted record is no longer in any file of the recording

### Requirement: A deleted page does not live on in the recording

When a page is deleted from the vault, the request and the reply of each record that names it by its reference or its path SHALL be blanked, and the record SHALL say so. This SHALL happen within one minute while the service runs, and otherwise before the recording can next be read. The warning SHALL say that a single deleted sentence can stay until its record's time is up.

#### Scenario: A page is deleted

- **WHEN** a page that two recalls had served is deleted from the vault
- **THEN** both records show their time, client and tool, and that their text was removed with the page
- **AND** the page's text is in no file of the recording

### Requirement: The recording has a size limit

The recording SHALL take at most 2 GB on an owner's machine and 500 MB in a cell. At that size the oldest records SHALL go first.

#### Scenario: The size is reached

- **WHEN** a new record would take the recording above its size
- **THEN** the oldest records are deleted until it fits

### Requirement: Only the owner reads the recording

The owner SHALL read the recording in the owner page, after the same sign-in that the switch needs. On the owner's own machine, a command SHALL also show it to a process that runs as the owner, so that the owner's own agents there can look for faults.

#### Scenario: Another owner

- **WHEN** the owner of one cell is signed in
- **THEN** no address that they can reach shows a record of another cell, or that one exists

#### Scenario: An agent on the owner's machine

- **WHEN** a process that runs as the owner calls the command on the owner's machine
- **THEN** it reads the recording
- **AND** the command cannot switch the recording on

### Requirement: The warning says who else could read it

The warning SHALL say whether the people who run the service could read the recording. For a cell it SHALL say that their everyday access cannot, that full administrator access reaches an open vault and its recording, that this is not done without the owner's yes, and that nothing technical prevents it.

#### Scenario: The warning in a cell

- **WHEN** the owner of a cell opens the switch
- **THEN** the warning names the full administrator access as the one way in which the operator could read the recording
