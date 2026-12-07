## ADDED Requirements

### Requirement: save_source takes an upload for a file on the client's disk

`save_source` SHALL accept `upload`, an object of `filename` and `size_bytes`, declaring one file on the client's disk. The same field definition SHALL serve `save_evidence`. `upload` SHALL exclude `files` and `content`. `size_bytes` SHALL be the file's size, read before the call.

#### Scenario: An agent declares a file it cannot attach

- **WHEN** an agent calls `save_source` with a title, a source kind and `upload` naming a file on its disk
- **THEN** the reply issues an upload ticket and nothing is stored yet
- **AND** no `files` handle was needed

#### Scenario: upload excludes the byte fields

- **WHEN** an agent calls `save_source` with `upload` and `files`
- **THEN** the call is refused before any ticket and the refusal names the field

### Requirement: An upload call validates the save at issue

An `upload` call SHALL run the save's own argument validation before it issues a ticket, so a save the call would refuse issues nothing and spends nothing. The refusal SHALL be the save's own.

#### Scenario: A bad argument refuses before the ticket

- **WHEN** an agent calls `save_source` with `upload` and an argument the save refuses
- **THEN** the refusal comes at issue, no ticket is written, and the refusal names the field

### Requirement: A save-bound upload ticket carries the save

The reply to an `upload` call SHALL issue a single-use ticket whose record carries the call's validated save arguments, bound to the issuing session. Its `next` SHALL serve one send line: a multipart POST with the token in a shell variable, `<file>` for the path, and a `sha256` field the line computes with `sha256sum`, falling back to `shasum -a 256`, and omits when neither tool prints a digest. The reply SHALL name a `status` read.

#### Scenario: One call and one send

- **WHEN** an agent calls `save_source` with `upload`, fills the served line and runs it once
- **THEN** the send's reply reports the save's outcome
- **AND** the agent makes no second call

### Requirement: A Source-bound send saves on arrival

When a Source-bound ticket's send is held, the server SHALL save the held bytes under the ticket's principal through the same command `save_source` runs, with the ticket's save arguments. The send's reply SHALL lead with the outcome the agent repeats to the person and SHALL carry the save's receipt.

#### Scenario: The send keeps the file

- **WHEN** the send of a Source-bound ticket lands
- **THEN** the original is stored under `Sources/` with the ticket's save fields
- **AND** the reply's outcome says the file is saved, with its stored hash

### Requirement: A failed Source save on arrival keeps the hold

When a Source-bound save on arrival is refused, the send's reply SHALL carry the held handle and the refusal, and the hold SHALL stay redeemable by `save_source` until it expires.

#### Scenario: The agent can still keep the file

- **WHEN** the save on arrival is refused
- **THEN** the send's reply names the refusal and carries the held `file`
- **AND** `save_source` with that `file` keeps it before the hold expires

### Requirement: A save-bound ticket's status is readable

A save-bound ticket's reply SHALL carry a `status` name that cannot redeem the ticket. `uploads.status` SHALL report its state with the same vocabulary a page ticket's read uses, on a personal server and on a Cloud cell.

#### Scenario: The send's outcome is readable after a break

- **WHEN** a save-bound ticket is sent and its reply is lost
- **THEN** `uploads.status` reports `saved` with the receipt, or `unknown` when the outcome cannot be proven

#### Scenario: Another session learns nothing

- **WHEN** a different session asks `uploads.status` for that name
- **THEN** the answer is identical to the answer for an unknown name

### Requirement: Save-bound upload refusals name the fix

Every refusal of an `upload` call or its send SHALL name the field or the change that fixes it: a malformed `upload` object names its field, an over-cap declaration names the cap, and a spent or refused send names the spent ticket's remedy.

#### Scenario: A spent ticket

- **WHEN** a ticket's send is refused after its claim
- **THEN** the reply says the upload is used and a retry needs a new one
