## MODIFIED Requirements

### Requirement: The originating login owns connector receipt disclosure

A signed personal receipt SHALL be available only to its originating owner account, client, and login, or to local administrative recovery. The issuer SHALL verify the login before connector release, except for a new save's own reference in the reply that accepts it. Lookup SHALL give identical results for missing and out-of-scope receipts. Lists, counts, and notices SHALL apply the same authority. A later login of the same client that sends an identical call SHALL receive only the settled outcome of the earlier save, never its reference or arguments.

#### Scenario: Another owner client checks a receipt

- **WHEN** a second client on the owner account asks for the first client's receipt
- **THEN** the result matches a missing reference
- **AND** the second client does not see the receipt in lists or counts or consume its failure notice

#### Scenario: A newly signed-in client retries an older login's save

- **WHEN** the same client resends a recognised write using the same original identity after signing in again
- **AND** the earlier save is open, or unknown within its eligibility
- **THEN** the service preserves the earlier save's eligible execution claim and runs nothing
- **AND** the reply says that an identical save was already sent
- **AND** the response does not disclose the earlier login's reference, arguments, or outcome

#### Scenario: A newly signed-in client resends a save that landed

- **WHEN** the same client resends a recognised write using the same original identity after signing in again
- **AND** the earlier save is proven applied within its retry window
- **THEN** the reply answers with that save's outcome and runs no new write
- **AND** the response does not disclose the earlier login's reference or arguments

#### Scenario: A newly signed-in client resends a save that was refused

- **WHEN** the same client resends a recognised write using the same original identity after signing in again
- **AND** the earlier save ended refused with `committed: false`
- **THEN** the call runs as a new save
- **AND** the earlier login and the local owner can still read the refused save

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

### Requirement: A resend of a queued save runs nothing

On a matching resend, the intake SHALL keep the claim of an open save, of an unresolved effect within its bounded eligibility, or of a confirmed outcome within its retry window. Turning acceptance off SHALL preserve existing claims. Only current receipt authority can obtain the reference and arguments. The same identity with a different payload SHALL remain a different save.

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
- **AND** after restart the originating login resends the same call after the ordinary retry window and within the save's eligibility
- **THEN** the reply names the original failed receipt and reports that its commit effect is unknown
- **AND** the service does not execute a new write

#### Scenario: The sweep settles an unresolved effect

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** its writer claim later proves the save complete, partial or refused
- **THEN** before the eligibility ends, the sweep ends the save applied, `SAVE_INCOMPLETE` naming its files, or kept with its refusal
- **AND** a matching resend receives that settled outcome

#### Scenario: An unresolved effect outlives its eligibility

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** its eligibility ends before its outcome is proved
- **THEN** a matching resend runs as a new save
- **AND** its reply says that an earlier identical save was never confirmed and tells the caller to check the target for a second copy
- **AND** the earlier receipt stays visible until the owner dismisses it

#### Scenario: A save commits before cleanup fails

- **WHEN** the canonical writer confirms a commit with a cleanup failure
- **THEN** the originating login can recover the same receipt with the commit confirmed and the failure reason
- **AND** the intake does not execute the save again

#### Scenario: An older release created two receipts

- **WHEN** more than one retained terminal receipt matches the originating login's resend
- **THEN** the service returns the latest matching receipt eligible for retry
- **AND** when the owner dismisses that receipt, a resend can find the surviving receipt before and after restart

