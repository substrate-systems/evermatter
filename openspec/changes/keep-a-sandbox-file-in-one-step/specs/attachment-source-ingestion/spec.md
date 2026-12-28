## ADDED Requirements

### Requirement: save_source takes an upload for a file on the client's disk

`save_source` SHALL accept `upload`, an object of an absolute `path` and an optional `filename`, declaring one file on the client's disk. The same field definition SHALL serve `save_evidence`. The kept name SHALL be the path's last segment unless `filename` names another. `upload` SHALL exclude `files` and `content`. The shipped skill SHALL name the `upload_files` sequence only for an older server that refuses `upload`, for several files at once and for an archive import.

#### Scenario: An agent declares a file it cannot attach

- **WHEN** an agent calls `save_source` with a title, a source kind and `upload` naming a file on its disk
- **THEN** the reply issues one save-bound ticket and nothing is stored yet
- **AND** no `files` handle was needed

#### Scenario: A path that is not absolute

- **WHEN** an agent calls `save_source` with an `upload.path` that starts with `~` or `$` or is relative
- **THEN** the call is refused at issue, the refusal names `upload.path` and says to pass the absolute path, and no ticket is written

#### Scenario: filename names the kept file

- **WHEN** an `upload` carries `filename` beside `path`
- **THEN** the file is kept under `filename`; without it, under the path's last segment

#### Scenario: upload excludes the byte fields

- **WHEN** an agent calls `save_source` with `upload` and `files`
- **THEN** the call is refused before any ticket and the refusal names the field

#### Scenario: An older server refuses upload

- **WHEN** the shipped skill describes keeping a file on the client's disk
- **THEN** it names the `upload_files` sequence only for a server that refuses the `upload` argument, for several files at once and for an archive import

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

A `save_source` or `save_evidence` call carrying `upload` SHALL bypass the implicit retry replay: a second identical call SHALL issue its own ticket, never replay the spent one. It SHALL never queue as a deferred write; it issues a ticket and writes nothing else.

#### Scenario: A repeated call issues a fresh ticket

- **WHEN** the same `upload` call runs twice within the retry window
- **THEN** each reply issues its own ticket and no stored reply is replayed

#### Scenario: A busy intake never queues the call

- **WHEN** an `upload` call meets a busy intake
- **THEN** it is refused rather than queued as a deferred write

### Requirement: The fields an upload call cannot take as sent

One list SHALL settle every field an `upload` call cannot take as sent: `passages`, `correction`, `import_identity`, `adoption`, `archive`, `transcriptions` and the service field `capture_reservation`. The ticket SHALL carry `correction` and `import_identity` to the save on arrival. The call SHALL refuse `passages`, `adoption`, `archive`, `transcriptions` and `capture_reservation` at issue, and the refusal SHALL name the field.

#### Scenario: A carried field rides the ticket

- **WHEN** an agent calls `save_source` with `upload` and `correction`
- **THEN** the ticket keeps the correction and the save on arrival runs it with the sent file

#### Scenario: A refused field is named at issue

- **WHEN** an `upload` call carries `adoption`, `archive`, `passages` or `transcriptions`
- **THEN** the call is refused at issue and the refusal names the field

### Requirement: A save-bound call issues one ticket bound to the save

An `upload` reply SHALL issue one single-use ticket with no declared size, bound to the call's validated save arguments and the issuing session. The one-request send route SHALL accept it, and on a personal server so SHALL the resumable session route; it SHALL spend once across both. It SHALL count against the per-login live-ticket limit. Its reply SHALL serve one line with the path already quoted in it and no placeholder.

#### Scenario: One call and one run

- **WHEN** an agent calls `save_source` with `upload` and runs the served line once, exactly as given
- **THEN** the line prints the save's outcome
- **AND** the agent makes no second call

#### Scenario: The ticket spends once across both routes

- **WHEN** a save-bound ticket has been spent on one route
- **THEN** a send or a session that presents it on either route is refused

### Requirement: An upload call's reply leads with one plain sentence

The reply to an `upload` call SHALL lead with the outcome sentence "The file is not kept yet." The run instruction and the served line SHALL sit in their own field. The ticket, the `status` read and other details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The call's reply stays plain

- **WHEN** an `upload` call issues its reply
- **THEN** its leading sentence is "The file is not kept yet."
- **AND** the run instruction and the served line sit in their own field

### Requirement: A Source-bound send saves on arrival

When a Source-bound ticket's send is held, the server SHALL save the held bytes under the ticket's principal, through the same command `save_source` runs, with the ticket's save arguments. The save SHALL run under a key derived from the ticket and SHALL never queue. The send's reply SHALL lead with one plain outcome sentence; its diagnostics part SHALL name only the status, the Source's page, ref and `cite`, and a reuse's `state`. The stored hash SHALL stay in the `uploads.status` read.

#### Scenario: The send keeps the file

- **WHEN** the send of a Source-bound ticket lands
- **THEN** the original is stored under `Sources/` with the ticket's save fields
- **AND** the reply's leading sentence says the file is saved, and its diagnostics part names the Source's page and ref and no hash
- **AND** `uploads.status` reads `saved` with the stored hash in its receipt

#### Scenario: A busy intake does not queue the arrival save

- **WHEN** an arrival save meets a busy write intake
- **THEN** it runs or is refused at once, and never enters the write intake queue. An admitted session retries a temporary refusal itself

### Requirement: A committed arrival save answers saved

An arrival save SHALL answer "Saved <title>." with HTTP 201 when it committed, also when its reply was withheld or `commit_answer` reads its refusal as committed; its status SHALL then read `saved` with `receipt: pending` until the receipt is known. A kept refusal that committed nothing SHALL NOT answer saved. An outcome still uncertain after checking the claim SHALL answer "Whether it was saved is not known yet." with HTTP 202.

#### Scenario: A committed save whose reply was withheld

- **WHEN** the arrival save commits but its reply cannot be read
- **THEN** the send answers "Saved <title>." with 201, and `uploads.status` later reads `saved` with the receipt

#### Scenario: A refusal that reports the save committed

- **WHEN** the arrival save's refusal reports `committed: true` and names no unapplied part
- **THEN** the send answers "Saved <title>." with 201, never "Not saved"

#### Scenario: A commit that may have left the file unapplied

- **WHEN** the arrival save's refusal reports `committed: true` and names the file as unapplied
- **THEN** the send answers "Whether it was saved is not known yet." with 202, and `uploads.status` never reads `saved` from that refusal

### Requirement: An arrival save of a file already saved names the earlier page

When an arrival save finds the file's exact bytes kept by an earlier save, the send SHALL answer 201 "Already saved as <title>; this save's title and details were not added.", naming the earlier page by its own title. Its diagnostics SHALL name that page and ref with `state: already_stored`, and `uploads.status` SHALL read `saved` with that receipt. A withheld or unreadable reply SHALL take that page from the save's own stored result, never from a lookup by the file's bytes.

#### Scenario: A second save of the same file

- **WHEN** a second `save_source` sends bytes that an earlier Source keeps
- **THEN** the personal line prints "Already saved as <the earlier title>; this save's title and details were not added."
- **AND** the Cloud line prints "Already saved. This attempt added no details." and names the earlier page in diagnostics
- **AND** the line exits 0
- **AND** no page carries the second save's title

#### Scenario: Its reply is withheld

- **WHEN** that save's reply is withheld or cannot be read
- **THEN** the send answers the same with 201, and `uploads.status` reads `saved` naming the earlier page, never `held` or `failed`

### Requirement: A failed Source save on arrival keeps the sent bytes redeemable

When a Source save is refused, the send SHALL answer HTTP 202 and put the code in diagnostics. If an upload session schedules a retry, the reply SHALL give the automatic retry deadline and no manual step. Otherwise the bytes SHALL stay redeemable and diagnostics SHALL name the saving step in `next`.

#### Scenario: The agent can still keep the file

- **WHEN** the save on arrival is refused and no further automatic retry is due
- **THEN** the send's reply names the refusal and either a kept save's ref and redeem call or the held `file`
- **AND** redeeming the kept save, or `save_source` with that `file`, stores it

### Requirement: A refused arrival save says held only while its hold lives

When no session takes over and no kept save owns the file, the reply SHALL name the redeem call only while the hold lives. With the hold gone, the reply SHALL say that whether the file was saved is not known yet, and name no redeem call.

#### Scenario: The hold is already spent

- **WHEN** an arrival save that wrote nothing is refused, its hold is gone and neither a session nor a kept save owns it
- **THEN** the reply says whether it was saved is not known yet, with HTTP 202 and no redeem call

### Requirement: A save-bound reply's status is readable

The reply to an `upload` call SHALL carry a `status` name that cannot redeem the ticket. `uploads.status` SHALL report its state with the vocabulary a page ticket's read uses, on a personal server and on a Cloud cell, and SHALL lead with an `outcome` sentence that the agent can repeat. A different session SHALL get the same answer as for an unknown name.

#### Scenario: The send's outcome is readable after a break

- **WHEN** a save-bound ticket is sent and its reply is lost
- **THEN** `uploads.status` reports the save's outcome, `waiting` with the retry deadline, or `unknown` when the outcome cannot be proven
- **AND** its `outcome` sentence names the saved file, the reason for refusal, the automatic retry deadline or what to do while the result is unknown

#### Scenario: Another session learns nothing

- **WHEN** a different session asks `uploads.status` for that name
- **THEN** the answer is identical to the answer for an unknown name

### Requirement: The status settles a withheld arrival save without writing

After an uncertain save, `uploads.status` SHALL read the session or check replay without writing. A commit or reuse reads `saved` with its receipt. A proven refusal with a live released hold reads `held` with redemption. Otherwise it reads `unknown`, never `failed`. A waiting session SHALL offer rechecking and cancellation. When an uncertain session ends, the status SHALL tell the sender to look for the file before sending again.

#### Scenario: The receipt arrives after a withheld reply

- **WHEN** the arrival save committed and its reply was withheld
- **THEN** a later `uploads.status` read answers `saved` with the receipt

#### Scenario: Nothing committed and the hold lives

- **WHEN** the arrival save's outcome was uncertain, nothing committed and no automatic session holds the file
- **THEN** `uploads.status` reads `held` with the `save_source` redeem call, never `failed`

#### Scenario: An unknown that cannot change

- **WHEN** the arrival save has ended outside an automatic session, its replay cannot tell whether it committed, and nothing holds the file
- **THEN** `uploads.status` reads `unknown` and names a new save of the same file, never a later read
- **AND** that save answers "Already saved as <title>" when this upload kept the file and the earlier save can be read
- **AND** when the earlier save cannot be read, the status text SHALL NOT promise that no second copy is kept

### Requirement: A held file's status follows its redeem

A hold that names a status SHALL keep that status current whichever path redeems it. A redeem that claims the hold SHALL mark the status `redeeming`; a committed redeem SHALL mark it `saved` with the receipt; an uncertain one SHALL read `unknown`. The status SHALL read `failed` only when the hold expired and no redeem claimed it, and SHALL name the expiry.

#### Scenario: A held file redeemed through the save call

- **WHEN** a held file is redeemed with `save_source` and the save commits
- **THEN** its upload's `uploads.status` reads `saved` with the receipt

#### Scenario: A redeem still running

- **WHEN** a redeem has claimed the hold and has not ended
- **THEN** the status reads progress or `unknown`, never `failed`

### Requirement: Save-bound upload refusals name the fix

Every refusal of an `upload` call or its send SHALL name the field or the change that fixes it. A malformed `upload` object names its field. An over-cap file names the cap. A refused send's reply SHALL say whether its ticket still works.

#### Scenario: A refused send that kept nothing

- **WHEN** a ticket's send is refused before it keeps anything
- **THEN** the reply says nothing was kept and the ticket still works
- **AND** the ticket takes another send, up to `MAX_SENDS` sends in all
