## ADDED Requirements

### Requirement: A save whose claim cannot be read is queued through that claim

Before the service queues a keyed save, it SHALL read the claim of the save's key and repeat a failed read within the intake wait and the call's answer budget. An unread claim SHALL count neither as a save nor as a free key. The save SHALL then be queued to run through that claim, with `committed: null` in its receipt. In its turn it SHALL run once, or be answered by the claim if the claim holds the save by then. The claim's age SHALL be judged at the acceptance.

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

When other saves wait in the queue, a call SHALL NOT run before them because the claim of its key is open. It SHALL get a queued receipt with `committed: null`. While the claim's own save still runs, the receipt SHALL only settle through that claim, and SHALL end as not confirmed if that save ends without a commit. When the claim's outcome is unknown and nothing runs it, the call SHALL run in its turn, unless a row of the call holds the claim.

#### Scenario: A resend of an unknown save behind a queue

- **WHEN** the outcome of a save is not known and nothing runs it
- **AND** another save waits in the queue when the client sends the same call again
- **THEN** the call gets a queued receipt and the waiting save is applied first
- **AND** the call is then applied, and its reply says that the save may stand twice

#### Scenario: A resend of a save that still runs

- **WHEN** a save still runs in another process
- **AND** other saves wait in the queue when the client sends the same call again
- **THEN** the call gets a queued receipt that settles with the outcome of the running save
- **AND** the text stands once

### Requirement: A busy refusal does not deny a save that its claim holds

A busy refusal of an eligible save SHALL say `committed: false` only when the key's claim was read and is free. A complete saved result SHALL answer that an identical save already landed. A claim that proves a commit without a complete saved result SHALL answer the committed-uncertain error with `committed: true`. Any other claim of the same arguments, and an unread one, SHALL answer a retryable refusal with `committed: null` that says that this send saved nothing.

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

#### Scenario: A claim that stays unread within an answer budget

- **WHEN** a save has an answer budget, the store stays busy, and the claim of its key cannot be read
- **THEN** the call answers within its budget with `committed: null`
- **AND** the answer says that this send saved nothing and names no receipt

### Requirement: The rules of a call's claim come before the rules of the queue

The rules on a call's claim SHALL apply before these: a busy save's receipt says `committed: false`; a save behind queued saves is queued at once; the same key with another payload is a different save; a refused save keeps its input. A key whose first save the queue accepted as a new save SHALL have no claim, so another payload under it stays a different save. A refusal with `committed: null` or `true` SHALL keep no input, because its redeem could write the save twice.

#### Scenario: Another payload under the key of a queued save

- **WHEN** a save with a key is queued as a new save
- **AND** the client sends another payload with the same key
- **THEN** both saves are applied

#### Scenario: A refusal that cannot rule out the save

- **WHEN** a busy save is refused with `committed: null` because its claim stayed unread
- **THEN** no kept input is listed for it
- **AND** the same call sent again later is saved once
