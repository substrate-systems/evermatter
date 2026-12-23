## ADDED Requirements

### Requirement: A save whose claim cannot be read passes no queued save

Before it queues a keyed save, the service SHALL read the claim of the save's key. A failed read SHALL count neither as a claim nor as a free key, and SHALL be repeated within the intake wait. When the claim stays unread behind a queue, the call SHALL run nothing and queue nothing, and SHALL answer a retryable refusal whose `committed` is null.

#### Scenario: A newer edit does not pass an older edit

- **WHEN** an edit of a page waits in the queue
- **AND** the owner sends a second edit of the same page whose claim cannot be read within the intake wait
- **THEN** the second edit is not run and not queued
- **AND** its answer is retryable with `committed: null`
- **AND** the same edit sent again after the claim can be read is applied after the first edit

#### Scenario: A remark on a page that still waits is not run early

- **WHEN** the create of a page waits in the queue
- **AND** the owner sends a remark on that page whose claim cannot be read within the intake wait
- **THEN** the call does not answer that the page is missing
- **AND** the remark sent again after the claim can be read lands on the created page

#### Scenario: One missed read costs nothing

- **WHEN** other saves wait in the queue
- **AND** the first read of a new save's claim fails and a later read within the intake wait finds the key free
- **THEN** the save is queued with its receipt

### Requirement: A resend of a save that landed is answered from its claim

When the claim of an eligible save's key holds a finished save, or was made for other arguments, the call SHALL be answered from that claim and SHALL NOT be queued or run. When the claim can be read, the call SHALL NOT wait for the queue, and SHALL wait for a busy store no longer than the intake wait. A complete saved result SHALL answer that an identical save already landed or repeat the first answer. Other arguments SHALL answer `IDEMPOTENCY_KEY_REUSED`, also when the store stays busy to the end.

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

### Requirement: A save of unknown outcome waits its turn

When other saves wait in the queue and the claim of a call's key belongs to a save that still runs or whose outcome is not known, the call SHALL NOT run before the waiting saves. It SHALL get a queued receipt that does not say that the save committed. The receipt SHALL settle through that claim in its turn, and a claim whose outcome stays unknown SHALL settle the receipt as not confirmed without a second run.

#### Scenario: A resend of an unknown save behind a queue

- **WHEN** the outcome of a save is not known
- **AND** another save waits in the queue when the client sends the same call again
- **THEN** the call gets a queued receipt and the waiting save is applied first
- **AND** the receipt settles as not confirmed
- **AND** the call has written nothing a second time

### Requirement: A busy refusal does not deny a save that its claim holds

A busy refusal of an eligible save SHALL say `committed: false` and keep the input only when the key's claim was read and is free, in every way that can end busy. A complete saved result SHALL answer that an identical save already landed. Any other claim of the same arguments, and an unread one, SHALL answer a retryable refusal whose `committed` is null, and SHALL keep no input.

#### Scenario: A resend within an answer budget meets a busy store

- **WHEN** a save with a key landed
- **AND** the client sends the same call again with an answer budget while the store stays busy past the budget
- **THEN** the answer says that an identical save already landed
- **AND** no kept input is recorded for the call

#### Scenario: A committed save without a complete result

- **WHEN** a claim says that its save committed and holds no complete result
- **AND** the client sends the same call again while the store stays busy
- **THEN** the answer is a retryable refusal with `committed: null`
- **AND** its code is not `MUTATION_BUSY`

#### Scenario: A first send meets a busy store

- **WHEN** the key of a save has no claim
- **AND** the store stays busy past the call's answer budget
- **THEN** the busy refusal says `committed: false`
- **AND** the input is kept
