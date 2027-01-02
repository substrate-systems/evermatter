# call-recording Specification Delta

## ADDED Requirements

### Requirement: Only the owner switches the recording on, on purpose

The recording SHALL be off until the vault's owner switches it on in the owner page. The page SHALL first show a warning that says what is recorded, where it lies, who can read it, how long it is kept and how to delete it. Only a second, separate confirmation SHALL switch it on. A confirmation SHALL be accepted once, and at most five minutes after its warning.

#### Scenario: The owner confirms the warning

- **WHEN** the signed-in owner opens the switch, reads the warning and confirms it within five minutes
- **THEN** the recording is on
- **AND** the owner page shows since when, and when it ends

#### Scenario: One step is not enough

- **WHEN** a request asks to switch the recording on without a confirmation that belongs to a shown warning
- **THEN** the recording stays off
- **AND** the reply holds the warning

#### Scenario: An old or used confirmation

- **WHEN** a confirmation is sent a second time, or more than five minutes after its warning
- **THEN** the recording's state does not change

### Requirement: A connected client can neither switch nor read nor delete the recording

No tool that a connected client can call SHALL switch, read, list or delete the recording. A token that was issued to a connected client or derived from the owner's key for one purpose, and a sign-in that is not bound to the vault's owner, SHALL NOT be accepted for it. A process that runs as the owner on the owner's machine can do all of this, and the warning SHALL say so.

#### Scenario: A connected agent tries

- **WHEN** a connected client sends its own token to an address of the recording
- **THEN** the request is refused
- **AND** the tool list of that client names no such tool

#### Scenario: An agent deletes a page

- **WHEN** a connected agent deletes a page that earlier recalls had served
- **THEN** every record stays as it was
- **AND** the record of the deletion itself is kept

### Requirement: The recording ends by itself

A recording SHALL end seven days after it was switched on, unless the owner ends it earlier or chose one without an end. Its records SHALL be deleted seven days after it ended. In a recording without an end, each record SHALL be deleted 30 days after it was made. A restart, an upgrade or a clock that moves back SHALL NOT extend any of these times.

#### Scenario: Seven days pass

- **WHEN** a recording was switched on seven days ago and the service was restarted in between
- **THEN** new calls are no longer recorded
- **AND** the owner page shows when it ended and when its records will be deleted

#### Scenario: The service was off when the time ran out

- **WHEN** the service starts after the day on which records were to be deleted
- **THEN** those records are deleted before the recording can be read

#### Scenario: A month of a recording without an end

- **WHEN** a recording without an end has run for more than 30 days
- **THEN** it still records
- **AND** it holds no record that is older than 30 days

### Requirement: The owner sees that a recording runs

While a recording is on, the owner page and the service's status SHALL say so. The warning and both places SHALL name the length that the owner chose.

#### Scenario: The status of the service

- **WHEN** the owner asks the program for its status while a recording is on
- **THEN** the answer says that requests and replies are recorded, since when and until when

### Requirement: A record holds the request and the reply as they were sent

For each call of a tool or a command, the recording SHALL keep the request's body, the reply's body as it left, the status, the time of arrival, the time at which the reply had left, the client's name as it sent it, and which program answered. A body above 2 MiB SHALL be kept up to that size, with its full size and a mark.

#### Scenario: A recall over the connector

- **WHEN** a client calls a recall while the recording is on
- **THEN** the record's reply is byte for byte the body that the client received, apart from masked places
- **AND** the record names the client

#### Scenario: A recall over the command address

- **WHEN** the hook of a coding agent asks for a recall over `/api`
- **THEN** the record holds its request and its reply

#### Scenario: A connection that stays open

- **WHEN** a client holds a stream open only to receive messages
- **THEN** no record is made for the stream
- **AND** each call that the client makes beside it has its own record

### Requirement: A call that failed is recorded too

A call that was refused, timed out, found no program to answer it, or was left by its client SHALL have a record with its outcome and, for the owner's call, its request as far as it came and the reply, if one was sent. These are the calls that an owner most often looks for.

#### Scenario: No program answers

- **WHEN** the owner's client, whose sign-in was confirmed a minute ago, calls while the program that answers is gone
- **THEN** its record holds the request and the reply that says so

#### Scenario: The client left

- **WHEN** a client closes the connection before the reply was complete
- **THEN** the record holds the request and says that the reply did not arrive whole

### Requirement: Credentials and files stay out of the recording as far as they are recognised

The recording SHALL keep no sign-in traffic and no header outside a closed list. It SHALL keep a file only by its name, size and type. In a request and in a reply it SHALL mask each card number and each labelled or known form of a key that saving would remove, at its exact place, and SHALL leave the text around it. The warning SHALL say that an ordinary password is not recognised.

#### Scenario: A key in a saved note

- **WHEN** a call saves a text that holds a key in a known form
- **THEN** the record shows a mask in its place and the rest of the text
- **AND** the key is in no file of the recording

#### Scenario: A key at the start of a line

- **WHEN** a tool's reply holds a text with a key in a known form at the start of a line, and the recording keeps the reply whole or cut
- **THEN** the key is in no file of the recording

#### Scenario: A long reply with dates and numbers

- **WHEN** a recall's reply holds ranges of dates, order numbers and amounts, and no credential
- **THEN** the record shows the whole reply unchanged

#### Scenario: A file is uploaded

- **WHEN** a client uploads a file while the recording is on
- **THEN** the record shows its name, size and type
- **AND** the file's content is in no file of the recording

### Requirement: A call of another person is recorded without its words

Where a vault serves people other than its owner, the recording SHALL keep for their calls only the time, the tool, the status and the size. The same SHALL hold for a call whose caller the program could not establish, and the page SHALL say which of the two it was. A failed call that no program answered SHALL count as the owner's when its credential was confirmed as the owner's within the last ten minutes.

#### Scenario: A guest's question

- **WHEN** a person who is not the vault's owner calls a recall while the recording is on
- **THEN** the record holds neither the question nor the reply

### Requirement: Calls are grouped by conversation as far as it is known

The recording SHALL group calls by the conversation that the client named. Where the client named none, it SHALL group them by client, sign-in and the pauses between calls, and the page SHALL mark that group as a guess that can mix agents working at the same time. The page SHALL show the calls of a group in their order, with the time between them.

#### Scenario: A client that names no conversation

- **WHEN** two agents of one sign-in call in turn and name no conversation
- **THEN** the page shows their calls in one group, marked as a guess

#### Scenario: From the question to the next action

- **WHEN** a recall was followed by a call that changed a page
- **THEN** the page leads from the recall to that call in one step
- **AND** it says that Evermatter does not receive the agent's final answer

### Requirement: A recall's record says what was left out and why

For a recall that the core answered itself, the record SHALL hold each considered candidate: its reference, the places that it competed for, the last stage that it reached (found, matched, ranked, fitted, released) and one reason where it stopped. Matching a candidate to the request and fitting it into the reply's room SHALL be separate stages with separate reasons. At most 2,000 candidates SHALL be kept, with the number of the others.

#### Scenario: Lost in the match

- **WHEN** a saved line was read but its words and its meaning were too far from the request
- **THEN** the record shows it at the stage `found`, with the reason of the match

#### Scenario: Lost in the room

- **WHEN** a saved line matched the request but the reply had no room left
- **THEN** the record shows it at the stage `ranked`, with the reason of the room
- **AND** the page shows it apart from the lines that the match dropped

#### Scenario: Not allowed for this caller

- **WHEN** a candidate was held back because this caller may not receive it
- **THEN** the record shows its reference and that reason, and none of its text

### Requirement: A reason is stated where the decision is made, or shown as unknown

The code that leaves a candidate out SHALL state the reason, from a closed set that recall's own code declares. No later step SHALL infer one. Where the reasons of a recall are missing, the page SHALL say so and SHALL NOT show an empty list. Beside the lists the page SHALL say that a page which recall never considered is in none of them.

#### Scenario: Python answered

- **WHEN** Python answered a recall
- **THEN** the record holds its request and its reply
- **AND** the page says "reasons not recorded"

### Requirement: A call never waits for the recording or fails because of it

Nothing of a record SHALL be written before the last byte of the reply was handed to the connection. The records that wait to be written SHALL be bounded by number and by size. When a bound is reached, the disk refuses a write or the recording's own code fails, the record SHALL be dropped and the call SHALL be unaffected. While the recording is off, no copy of a request or a reply SHALL be made for it.

#### Scenario: More calls than can be written

- **WHEN** calls arrive faster than the recording can write them
- **THEN** the memory for waiting records stays within its bound
- **AND** each dropped call is counted

#### Scenario: The recording is off

- **WHEN** calls are answered while the recording is off
- **THEN** no file of the recording grows

### Requirement: A gap is visible

Each record that was dropped, and each that the size limit removed before its time, SHALL be counted by cause. The page SHALL show each gap at its place in time, with the number of missing calls.

#### Scenario: The disk is full

- **WHEN** a write of the recording fails because the disk is full
- **THEN** the caller has already received the same reply as without the recording
- **AND** the page shows a gap with the number of calls and the cause

### Requirement: The words stay in the vault's own private state

The recording SHALL lie only in the state of the vault that it belongs to, outside the vault's folder, readable only by the account that runs the service. Its words SHALL NOT appear in a process log, a metric, an error report, the call ledger, search, recall, an export, a backup that Evermatter makes, or any reply to a connected client. The warning SHALL say that a copy of the whole disk takes the recording too.

#### Scenario: A phrase that exists once

- **WHEN** a unique phrase is sent in a call while the recording is on, and a backup and an export are made
- **THEN** the phrase is in the recording and in the vault's answer to that caller
- **AND** it is in no log, metric, error report, export or backup

#### Scenario: The recording's code stops with an error

- **WHEN** the recording's code fails while it holds a request
- **THEN** the error that is logged names the place in the code and no word of the request

### Requirement: The owner deletes one record or all of them

The owner SHALL be able to delete one record, and to delete every record in one action, whether the recording is on or off. Deleted records SHALL be overwritten in the file that held them. The warning SHALL say that text of a page that was deleted from the vault stays in the recording until the owner deletes it there or its time is up.

#### Scenario: Delete everything

- **WHEN** the owner deletes the recording
- **THEN** the page shows no record
- **AND** a phrase from a deleted record is in no file of the recording

### Requirement: The recording has a size limit

The recording SHALL take at most 2 GB. At that size the oldest records SHALL go first.

#### Scenario: The size is reached

- **WHEN** a new record would take the recording above its size
- **THEN** the oldest records are deleted until it fits
- **AND** the page shows a gap for them

### Requirement: Only the owner reads the recording

The owner SHALL read the recording in the owner page, after the same sign-in that the switch needs. A command SHALL also show it to a process that runs as the owner on the owner's machine, so that the owner's own agents there can look for faults. That command SHALL NOT switch the recording on.

#### Scenario: An agent on the owner's machine

- **WHEN** a process that runs as the owner calls the command
- **THEN** it reads the recording

### Requirement: A Cloud cell offers no recording yet

In a Cloud cell the switch SHALL NOT exist, and no request or reply SHALL be recorded, until a change of its own has specified where the recording lies there and who can reach it.

#### Scenario: The owner of a cell

- **WHEN** the owner of a cell opens the owner page
- **THEN** no switch for a recording is shown
- **AND** a request to an address of the recording is refused
