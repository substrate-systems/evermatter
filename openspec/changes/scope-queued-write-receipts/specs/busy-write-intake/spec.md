## ADDED Requirements

### Requirement: The originating login owns connector receipt disclosure

A signed personal receipt SHALL be available only to its originating owner account, client, and login, or to local administrative recovery. The issuer SHALL verify the login before connector release, except for a new save's own reference in the reply that accepts it. Lookup SHALL give identical results for missing and out-of-scope receipts. Lists, counts, and notices SHALL apply the same authority.

#### Scenario: Another owner client checks a receipt

- **WHEN** a second client on the owner account asks for the first client's receipt
- **THEN** the result matches a missing reference
- **AND** the second client does not see the receipt in lists or counts or consume its failure notice

#### Scenario: A newly signed-in client retries an older login's save

- **WHEN** the same client resends a recognised write using the same original identity after signing in again
- **THEN** the service preserves the earlier save's eligible execution claim
- **AND** the response does not disclose the earlier login's reference, arguments, or outcome

#### Scenario: The issuer cannot confirm a previously valid login

- **WHEN** a connector has cached evidence for a login that the issuer cannot confirm
- **THEN** the connector receives no reference, arguments, outcome, counts, or failure notice of an earlier save
- **AND** a new save is accepted within its login's bound, except a fetched Source, as "A new save whose login check cannot finish is accepted and verified before the replay" specifies, and its reply names only that save's own reference
- **AND** a lookup that the service could not verify before reading a receipt, or a list or resend that it could not verify, returns a retryable refusal, not a missing reference
- **AND** a status reply marks only its intake counts unknown
- **AND** the next eligible save can name a failure that this reply could not disclose

#### Scenario: A token refresh keeps the same login

- **WHEN** a connector refreshes its token and the issuer confirms the same login
- **THEN** that login can still check its receipt
- **AND** a resend using the same original identity runs no new write
- **AND** the resend returns the receipt when the service can verify the stored login

#### Scenario: An owner recovers a legacy receipt

- **WHEN** an owner uses the existing local administrative intake command to open a receipt with no verified client binding
- **THEN** the receipt remains available with the recorded outcome and arguments
- **AND** an authenticated connector cannot look up the legacy receipt through a different ingress

#### Scenario: A refresh leaves older access identifiers outside the index

- **WHEN** a verified login's indexed results may omit older access identifiers
- **THEN** lists, counts, and notices mark their coverage partial and withhold queue position
- **AND** a login with no older access identifier gets complete coverage and its queue position
- **AND** the drainer can restore exact lookup after it verifies an older access identifier with the issuer
- **AND** matching a reference starts no issuer lookup for that reference

#### Scenario: Two older receipts precede a token refresh

- **WHEN** a legacy receipt for a previous access identifier lacks a stored family
- **AND** the latest retained receipt for that write identity belongs to another login
- **THEN** the original login can recover the earlier receipt by exact reference
- **AND** a resend that cannot verify the earlier receipt runs no new write

#### Scenario: A legacy owner ingress asks for a signed receipt

- **WHEN** a legacy owner ingress without a client login asks for a personal connector's receipt
- **THEN** the lookup matches a missing reference
- **AND** the local administrative recovery command can still read the receipt

### Requirement: Legacy scope index maintenance stays off the save path

The drainer SHALL build the legacy scope projection in bounded transactions and reserve turns while saves are pending. It SHALL preserve completed progress across restarts and delay retries when work is blocked. Saves SHALL NOT start a legacy scope index build.

#### Scenario: A legacy scope index build cannot finish

- **WHEN** a legacy scope backfill is interrupted or exceeds one batch's allowance
- **THEN** the drainer resumes after the last completed batch on its next allowed attempt
- **AND** saves do not start another scope index build

## MODIFIED Requirements

### Requirement: A resend of a queued save runs nothing

On a matching resend, the intake SHALL keep the claim of an open save, an unresolved effect, or a confirmed outcome within its retry window. Turning acceptance off SHALL preserve existing claims. Only current receipt authority can obtain the reference and outcome. The same identity with a different payload SHALL remain a different save.

#### Scenario: HTTP begins serving before the drainer starts

- **WHEN** the HTTP service accepts requests before the drainer starts
- **THEN** a matching resend receives its retained receipt under current authority
- **AND** when the service cannot verify durable claims it returns a retryable refusal without executing the save
- **AND** it accepts no new queued save before the drainer starts

#### Scenario: A resend while queued runs nothing

- **WHEN** the login that sent a queued save resends the same call with the same idempotency identity
- **THEN** the reply is the same queued receipt
- **AND** only one commit results

#### Scenario: An authorization session accompanies a resend

- **WHEN** an owner resends an accepted write with the same execution identity and a verified authorization session
- **THEN** the intake preserves the earlier claim and runs no new write
- **AND** the authorization session receives no receipt details

#### Scenario: A reused identity with a different payload is a different save

- **WHEN** a save is queued
- **AND** the caller sends a different payload with the same idempotency key
- **THEN** both saves are applied as separate commits

#### Scenario: A resend after an unresolved effect keeps the same failure receipt

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** after restart the originating login resends the same call after the ordinary retry window
- **THEN** the reply names the original failed receipt and reports that its commit effect is unknown
- **AND** the service does not execute a new write

#### Scenario: A save commits before cleanup fails

- **WHEN** the canonical writer confirms a commit with a cleanup failure
- **THEN** the originating login can recover the same receipt with the commit confirmed and the failure reason
- **AND** the intake does not execute the save again

#### Scenario: An older release created two receipts

- **WHEN** more than one retained terminal receipt matches the originating login's resend
- **THEN** the service returns the latest matching receipt eligible for retry
- **AND** when the owner dismisses that receipt, a resend can find the surviving receipt before and after restart

### Requirement: A failed queued save stays visible

On failure outside contention, the intake SHALL keep the original arguments and public refusal. It SHALL leave failed saves for owner review. The owner SHALL be able to list open and failed saves and dismiss failures before a possible commit. The local owner SHALL be able to dismiss a possible commit after checking its effect. An applied save SHALL keep its compact outcome and discard its arguments.

#### Scenario: A stale edit fails visibly

- **WHEN** a queued `edit_memory` carries a hash guard
- **AND** the page changes before the edit is applied
- **THEN** the save is recorded `failed` with the guard's refusal
- **AND** reading it returns the refusal and the original arguments

#### Scenario: An owner tries to dismiss an unresolved effect

- **WHEN** the owner asks to dismiss a save with an unknown effect or a recorded commit boundary
- **THEN** the original receipt and its retry claim remain available
- **AND** dismissal explains that the owner should check for the original effect

#### Scenario: The local owner dismisses a checked unresolved effect

- **WHEN** the local owner checks the original effect and dismisses the save with the local administrative intake command
- **THEN** the receipt is removed and the service does not replay the save
- **AND** a later identical save runs as a new save
- **AND** a connector caller still cannot dismiss a save

### Requirement: The intake stays off the uncontended path

An uncontended save SHALL skip intake storage except to check retries or notices or prepare legacy retry indexes. If retained failures cannot be checked, that first save SHALL return a retryable refusal with unknown effect.

An idle drainer SHALL poll at most once every few minutes. It SHALL preserve vault identities and SHALL write only to prepare the legacy scope index.

#### Scenario: An unreadable intake store does not block an ordinary save

- **WHEN** startup did not establish claim coverage
- **AND** a subsequent private path check establishes that the intake database is absent
- **AND** an otherwise eligible save does not meet contention
- **THEN** the save commits as it would without the intake

#### Scenario: An idle legacy store defers the retry index build

- **WHEN** a service starts on a legacy store with retained failures and no open saves
- **THEN** startup does not scan the failures or write to the intake
- **AND** the first eligible save prepares the retry indexes and checks the retained failures before it can execute
