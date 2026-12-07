## ADDED Requirements

### Requirement: save_source takes an upload for a file on the client's disk

`save_source` SHALL accept `upload`, an object of `filename` and an optional `size_bytes`, declaring one file on the client's disk. The same field definition SHALL serve `save_evidence`. `upload` SHALL exclude `files` and `content`. The shipped skill SHALL name the `upload_files` sequence as the fallback for one case only: an older server that refuses the `upload` argument.

#### Scenario: An agent declares a file it cannot attach

- **WHEN** an agent calls `save_source` with a title, a source kind and `upload` naming a file on its disk
- **THEN** the reply issues a save-bound claim or ticket and nothing is stored yet
- **AND** no `files` handle was needed

#### Scenario: upload needs no declared size

- **WHEN** an agent calls `save_source` with `upload` carrying only `filename` on a personal server
- **THEN** the reply issues a save-bound claim, which carries no send rights

#### Scenario: A sizeless call on Cloud takes its ticket at once

- **WHEN** an agent calls `save_source` with `upload` carrying only `filename` on a Cloud cell
- **THEN** the reply issues the one-request send ticket itself, capped at the cell's cap
- **AND** no claim is written

#### Scenario: The filename rule stays on upload_files

- **WHEN** `upload_files` is called with a `filename` and no `size_bytes`
- **THEN** it is refused as today, while `save_source` accepts `upload` with `filename` alone

#### Scenario: upload excludes the byte fields

- **WHEN** an agent calls `save_source` with `upload` and `files`
- **THEN** the call is refused before any ticket and the refusal names the field

#### Scenario: An older server refuses upload

- **WHEN** the shipped skill describes keeping a file on the client's disk
- **THEN** it names the `upload_files` sequence only for a server that refuses the `upload` argument

### Requirement: An upload call validates the save at issue

An `upload` call SHALL run the save's own argument validation before it issues a ticket. The declared file SHALL stand in for `files`, so every check that branches on `files` answers as if the file were attached. A save the call would refuse issues nothing and spends nothing. The refusal SHALL be the save's own.

#### Scenario: A bad argument refuses before the ticket

- **WHEN** an agent calls `save_source` with `upload` and an argument the save refuses
- **THEN** the refusal comes at issue, no ticket is written, and the refusal names the field

#### Scenario: link describes the declared file

- **WHEN** an `upload` call carries `link`
- **THEN** the record's checks run with the declared file as the file `link` describes

#### Scenario: A correction keeps its file branch

- **WHEN** an `upload` call carries `correction`
- **THEN** the correction validates with the declared file as its one new original, not as a metadata-only one

#### Scenario: The digest binds the declared file

- **WHEN** an `upload` call carries `expected_sha256`
- **THEN** it binds the declared file, and no text digest is checked

### Requirement: An upload call never replays or queues

A `save_source` or `save_evidence` call carrying `upload` SHALL bypass the implicit retry replay: a second identical call SHALL issue its own credential, never replay the spent one. It SHALL never queue as a deferred write; it issues a claim or ticket and writes nothing else.

#### Scenario: A repeated call issues a fresh credential

- **WHEN** the same `upload` call runs twice within the retry window
- **THEN** each reply issues its own claim or ticket and no stored reply is replayed

#### Scenario: A busy intake never queues the call

- **WHEN** an `upload` call meets a busy intake
- **THEN** it is refused rather than queued as a deferred write

### Requirement: The fields an upload call cannot take as sent

One list SHALL settle every field an `upload` call cannot take as sent: `passages`, `correction`, `import_identity`, `adoption`, `archive` and `transcriptions`. The ticket SHALL carry `correction` and `import_identity` to the save on arrival. The call SHALL refuse `passages`, `adoption`, `archive` and `transcriptions` at issue, and the refusal SHALL name the field.

#### Scenario: A carried field rides the ticket

- **WHEN** an agent calls `save_source` with `upload` and `correction`
- **THEN** the ticket keeps the correction and the save on arrival runs it with the sent file

#### Scenario: A refused field is named at issue

- **WHEN** an `upload` call carries `adoption`, `archive`, `passages` or `transcriptions`
- **THEN** the call is refused at issue and the refusal names the field

### Requirement: A save-bound call issues a claim or a ticket bound to the save

An `upload` reply SHALL bind the call's validated save arguments and the issuing session. A declared `size_bytes` SHALL issue the ticket at once. Without one, a personal server SHALL issue a save-bound claim; a Cloud cell SHALL issue its one-request ticket at once. Its `next` SHALL serve one send line: a multipart POST with the token in a shell variable and `<file>` for the path. The line SHALL compute a `sha256` field with `sha256sum` or `shasum -a 256`, omitting it when neither prints one.

#### Scenario: One call and one send

- **WHEN** an agent calls `save_source` with `upload`, fills the served line and runs it once
- **THEN** the send's reply reports the save's outcome
- **AND** the agent makes no second call

#### Scenario: A declared size issues the ticket at once

- **WHEN** an agent calls `save_source` with `upload` carrying `filename` and `size_bytes`
- **THEN** the reply issues the send ticket itself, and no claim is written

### Requirement: An upload call's reply leads with one plain sentence

The reply to an `upload` call SHALL lead with the outcome sentence "The file is not kept yet." The run instruction and the served line SHALL sit in their own field. The claim or ticket, the `status` read and other details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The call's reply stays plain

- **WHEN** an `upload` call issues its reply
- **THEN** its leading sentence is "The file is not kept yet."
- **AND** the run instruction and the served line sit in their own field

### Requirement: A Source-bound send saves on arrival

When a Source-bound ticket's send is held, the server SHALL save the held bytes under the ticket's principal. The save SHALL run the same command `save_source` runs, with the ticket's save arguments. The send's reply SHALL lead with one plain outcome sentence the agent repeats to the person and SHALL carry the save's receipt in a marked diagnostics part.

#### Scenario: The send keeps the file

- **WHEN** the send of a Source-bound ticket lands
- **THEN** the original is stored under `Sources/` with the ticket's save fields
- **AND** the reply's leading sentence says the file is saved, and its stored hash sits in the diagnostics part

### Requirement: A failed Source save on arrival keeps the sent bytes redeemable

When a Source-bound save on arrival is refused, the send's reply SHALL carry the refusal and the sent bytes SHALL stay redeemable. A refusal whose covered save kept its input SHALL name the kept save's ref and the redeem call; a refusal that kept no input SHALL carry the held `file`, which `save_source` redeems before the hold expires.

#### Scenario: The agent can still keep the file

- **WHEN** the save on arrival is refused
- **THEN** the send's reply names the refusal and either a kept save's ref and redeem call or the held `file`
- **AND** redeeming the kept save, or `save_source` with that `file`, stores it

#### Scenario: A committed save whose reply never arrived

- **WHEN** the arrival save commits but its reply cannot be read
- **THEN** the send's reply answers the save's stored receipt at its destination, or `unknown` when nothing can be proven — never `failed`

### Requirement: A save-bound reply's status is readable

The reply to an `upload` call SHALL carry a `status` name that cannot redeem the claim or ticket. The name SHALL survive the exchange onto the minted ticket, which SHALL store it; every status writer SHALL use the stored name. `uploads.status` SHALL report its state with the same vocabulary a page ticket's read uses, on a personal server and on a Cloud cell.

#### Scenario: A claim's status keeps updating after the exchange

- **WHEN** a claim's exchange mints its ticket
- **THEN** the ticket stores the claim's `status` name, and later status writes land on it

#### Scenario: The send's outcome is readable after a break

- **WHEN** a save-bound ticket is sent and its reply is lost
- **THEN** `uploads.status` reports `saved` with the receipt, or `unknown` when the outcome cannot be proven

#### Scenario: Another session learns nothing

- **WHEN** a different session asks `uploads.status` for that name
- **THEN** the answer is identical to the answer for an unknown name

### Requirement: Save-bound upload refusals name the fix

Every refusal of an `upload` call, its exchange or its send SHALL name the field or the change that fixes it. A malformed `upload` object names its field. An over-cap declaration names the cap. A refused send's or exchange's reply SHALL say whether its ticket or claim still works.

#### Scenario: A refused send that kept nothing

- **WHEN** a ticket's send is refused before it keeps anything
- **THEN** the reply says nothing was kept and the ticket still works
- **AND** the ticket takes another send, up to `MAX_SENDS` sends in all
