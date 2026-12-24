## ADDED Requirements

### Requirement: A save whose claim cannot be read is queued through that claim

Before the service queues a keyed save, it SHALL read the claim of the save's key and repeat a failed read within the intake wait and the call's answer budget, or for a short moment if they are spent. An unread claim SHALL count neither as a save nor as a free key. The save SHALL then be queued to run through that claim. In its turn it SHALL run once, or be answered by the claim if the claim holds the save by then. The claim's age SHALL be judged at the acceptance.

#### Scenario: A newer edit does not pass an older edit

- **WHEN** an edit of a page waits in the queue
- **AND** the owner sends a second edit of the same page whose claim cannot be read within the intake wait
- **THEN** the second edit is queued and its receipt says `committed: null`
- **AND** it is applied once, after the first edit

#### Scenario: A remark on a page that still waits lands on it

- **WHEN** the create of a page waits in the queue
- **AND** the owner sends a remark on that page whose claim cannot be read within the intake wait
- **THEN** the remark is queued and lands on the created page

#### Scenario: One missed read costs nothing

- **WHEN** other saves wait in the queue
- **AND** the first read of a new save's claim fails and a later read within the intake wait finds the key free
- **THEN** the save is queued as a new save

#### Scenario: The save had landed before

- **WHEN** a save landed without the queue
- **AND** the client sends the same call again behind a queue and its claim cannot be read
- **THEN** the call is queued, and its receipt settles as applied
- **AND** the text stands once

#### Scenario: Another process makes the save before its turn

- **WHEN** a save waits in the queue to run through its claim
- **AND** another process saves the same call under the same key first
- **THEN** the receipt settles as applied
- **AND** the text stands once

#### Scenario: The same text is saved again on purpose

- **WHEN** the retry window of a landed save has ended
- **AND** the owner saves the same text again behind a queue and the old claim cannot be read
- **THEN** the text is saved a second time

#### Scenario: The claim is gone before the save's turn

- **WHEN** the retry window of a landed save ends while the same call waits in the queue on its unread claim
- **AND** another save removes the expired claim before the call's turn
- **THEN** the text is saved a second time, because nothing shows any more that it had landed

#### Scenario: The service stops during the run

- **WHEN** the service stops while it applies a save that runs through its claim
- **THEN** the save runs again after the start if the stop came before its commit could begin
- **AND** it otherwise ends as applied or as not confirmed, and is not run again by itself

### Requirement: An answer does not deny a save whose claim was not asked

Until the claim has been asked, each answer about a save that waits on its unread or unknown claim SHALL say `committed: null`: its receipt, the answer to the same call sent again, and the failure of a save that the queue gave up or whose login ended before it ran.

#### Scenario: The same call is sent again while the save waits

- **WHEN** a save waits in the queue on its unread claim
- **AND** the client sends the same call again
- **THEN** the answer names the same receipt and says `committed: null`

#### Scenario: The queue gives the save up before the claim is asked

- **WHEN** a save landed, and the same call is queued because its claim cannot be read
- **AND** a busy store holds the call at the head of the queue until the queue gives it up
- **THEN** the failure says `committed: null` and that it is not known whether an earlier send landed
- **AND** it tells the caller to read the target before the save is sent again
- **AND** the same call sent again within the retry window, once its claim can be read, answers that an identical save already landed

### Requirement: A save with an unread claim is refused only in its turn

A save that its arguments or the declared values condemn is refused at once and is not queued, unless its claim is unread or unknown. Such a save SHALL be queued, and SHALL be refused in its turn if the claim does not hold it.

#### Scenario: The queued save is refused

- **WHEN** a remark is queued through its unread claim and its page does not exist when its turn comes
- **THEN** the receipt ends as failed with that refusal
- **AND** after the retry window the same call is saved if the page exists by then

#### Scenario: The unread claim belongs to other arguments

- **WHEN** a save is queued through an unread claim that was made for other arguments
- **THEN** the save fails in its turn with `IDEMPOTENCY_KEY_REUSED`
- **AND** its input stays with its receipt

### Requirement: A resend of a save that landed is answered from its claim

When the claim of an eligible save's key can be read and holds a finished save, or was made for other arguments, the call SHALL be answered from that claim and SHALL NOT be queued or run. It SHALL NOT wait for the queue, and SHALL wait for a busy store no longer than the intake wait. A complete saved result SHALL answer that an identical save already landed or repeat the first answer. Other arguments SHALL answer `IDEMPOTENCY_KEY_REUSED`, also when the store stays busy to the end.

#### Scenario: A resend behind a queue stores nothing

- **WHEN** a save with a key landed without the queue
- **AND** other saves wait in the queue when the client sends the same call again
- **THEN** the answer says that the save is stored
- **AND** the text stands once after the queue has drained

#### Scenario: Other arguments under a used key

- **WHEN** a save with a key landed
- **AND** the client sends other arguments with the same key while the store stays busy
- **THEN** the call answers `IDEMPOTENCY_KEY_REUSED`
- **AND** nothing is queued

### Requirement: A call whose claim is open waits its turn

When other saves wait in the queue, a call SHALL NOT run before them because the claim of its key is open. It SHALL get a queued receipt with `committed: null`. When the claim's outcome is unknown and nothing runs it, the call SHALL run in its turn, unless a row of the call holds the claim.

#### Scenario: A resend of an unknown save behind a queue

- **WHEN** the outcome of a save is not known and nothing runs it
- **AND** another save waits in the queue when the client sends the same call again
- **THEN** the call gets a queued receipt and the waiting save is applied first
- **AND** the call is then applied, and its reply says that the save may stand twice if the save adds content

### Requirement: An unknown claim stands until a run writes

A call that runs at once and that no row holds ends the unknown claim of its own identity first. If its run ends without a write, the unknown claim SHALL stand again, and the next answer SHALL NOT deny the earlier save. If the caller has left with a receipt that runs the call again, the claim SHALL stay ended.

#### Scenario: A resend of an unknown save meets a busy store

- **WHEN** the outcome of a save is not known, nothing runs it, and no save waits in the queue
- **AND** the client sends the same call again on a way that can queue it, while the store stays busy
- **THEN** the call gets a queued receipt with `committed: null`
- **AND** the call is applied once when the store is free

#### Scenario: A caller leaves with a receipt before the run is refused

- **WHEN** a call replaced its unknown claim, and its caller left with a receipt while the call still ran
- **AND** the run is then refused without a write
- **THEN** the receipt runs the call again and ends with that run's outcome

### Requirement: A receipt behind a running save settles only through its claim

While the claim's own save still runs, the receipt of the same call SHALL only settle through that claim. It SHALL NOT run the write, and SHALL end as not confirmed if that save ends without a commit. When the queue has no room for the receipt, the call SHALL answer `MUTATION_ACKNOWLEDGEMENT_PENDING` with `committed: null`.

#### Scenario: A resend of a save that still runs

- **WHEN** a save still runs in another process
- **AND** other saves wait in the queue when the client sends the same call again
- **THEN** the call gets a queued receipt that settles with the outcome of the running save
- **AND** the text stands once

### Requirement: A busy refusal does not deny a save that its claim holds

A busy refusal of an eligible save SHALL say `committed: false` only when the key's claim was read and is free. A complete saved result SHALL answer that an identical save already landed. A claim that proves a commit without a complete result SHALL answer the committed-uncertain error with `committed: true`, even with a stored terminal record. Another claim of the same arguments, and an unread one, SHALL answer a retryable refusal with `committed: null` that says that this send saved nothing.

#### Scenario: A resend within an answer budget meets a busy store

- **WHEN** a save with a key landed
- **AND** the client sends the same call again with an answer budget while the store stays busy past the budget
- **THEN** the answer says that an identical save already landed
- **AND** no kept input is recorded for the call

#### Scenario: A committed save without a complete result

- **WHEN** a claim says that its save committed and holds no complete result
- **AND** the client sends the same call again while the store stays busy
- **THEN** the answer is `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` with `committed: true`
- **AND** it tells the caller not to send the save under a new key

#### Scenario: A first send meets a busy store

- **WHEN** the key of a save has no claim
- **AND** the store stays busy past the call's answer budget
- **THEN** the busy refusal says `committed: false`
- **AND** the input is kept

#### Scenario: A first send whose claim is read late

- **WHEN** the key of a save has no claim and the store stays busy past the call's answer budget
- **AND** the first read of the claim fails and a read within the short moment after it succeeds
- **THEN** the busy refusal says `committed: false`
- **AND** the input is kept

#### Scenario: A claim that stays unread within an answer budget

- **WHEN** a save has an answer budget, the store stays busy, and the claim of its key cannot be read
- **THEN** the call answers a short moment after its budget at the latest, with `committed: null`
- **AND** the answer says that this send saved nothing and names no receipt

### Requirement: A queue without room does not deny a save

When the queue cannot take a call whose claim is unread or unknown, the call SHALL answer a retryable refusal with `committed: null`. This SHALL hold when the queue is full, has not counted yet what it holds, or already holds the most saves of a login that is not verified. The refusal SHALL say that this send saved nothing, that no copy of it is kept, and that it is not known whether an earlier send landed. It SHALL ask for the same call again.

#### Scenario: A full queue and a claim that cannot be read

- **WHEN** a save landed and the queue is full
- **AND** the client sends the same call again and its claim cannot be read
- **THEN** the call answers `WRITE_INTAKE_BUSY` with `committed: null`
- **AND** no kept input is listed for it
- **AND** the same call sent again within the retry window, after the queue has drained, leaves the text once

### Requirement: The rules of a call's claim come before the rules of the queue

The rules on a call's claim SHALL apply before these rules:

- A busy save's receipt says `committed: false`.
- A save behind queued saves is queued at once.
- The same key with another payload is a different save.
- A refused save keeps its input.

A key whose first save was queued as a new save SHALL have no claim, so another payload under it is a different save. A refusal that these rules give with `committed: null` or `true` SHALL keep no input, because its redeem could write twice.

#### Scenario: Another payload under the key of a queued save

- **WHEN** a save with a key is queued as a new save
- **AND** the client sends another payload with the same key
- **THEN** both saves are applied

#### Scenario: A refusal that cannot rule out the save

- **WHEN** a busy save is refused with `committed: null` because its claim stayed unread
- **THEN** no kept input is listed for it
- **AND** the same call sent again later is saved once
