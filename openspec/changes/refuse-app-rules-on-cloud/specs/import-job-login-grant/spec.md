## ADDED Requirements

### Requirement: A Cloud job rests on its stored login between requests

A Cloud gateway proves a login only inside a live request. Before each batch and at commit, a Cloud import job SHALL therefore check that the serving cell is the cell that accepted it, with the source release, the target authority and the deadline. Any other check that needs a live login SHALL NOT accept the stored one. A batch or a restart SHALL NOT move the deadline.

#### Scenario: An import finishes after its request ends

- **WHEN** an app starts an import on a Cloud cell and its request ends
- **THEN** the batches run and the job completes inside its window, and another connected app of the same owner reads the same status

#### Scenario: A job in another cell gains nothing

- **WHEN** a stored job is served by a cell other than the one that accepted it
- **THEN** its next batch commits no row and the job pauses with `authority_lost`

### Requirement: A Cloud import starts and continues on the login of its request

A start or a continuation of a Cloud import that comes with a gateway login SHALL need that login to be live for that request. A request without a gateway login carries no login to check.

#### Scenario: A continuation needs a live login

- **WHEN** a paused Cloud job is continued with a gateway login that the gateway does not prove for that request
- **THEN** the continuation refuses, and the deadline does not move

### Requirement: No batch commits after the deadline

A batch can wait for the write lock past the job's deadline. The job SHALL therefore read the deadline again inside the transaction that commits the batch. A batch that is past the deadline SHALL commit no row, and the job SHALL pause with `time_cap`. A loss of access that the same check finds SHALL be named as `authority_lost`. This SHALL apply to every job that has a deadline.

#### Scenario: A batch waits past the deadline

- **WHEN** a batch starts before the deadline and gets the write lock after it
- **THEN** no row of that batch is stored, the checkpoint does not move, and the job pauses with `time_cap`

### Requirement: A Cloud import outlives its app for one hour at most

A Cloud import SHALL run on after its app is disconnected, until its deadline at most: one hour after its start or its last continuation. Any app of the same owner SHALL be able to continue or cancel it, whichever app started it.

#### Scenario: The app that started an import is disconnected

- **WHEN** an app starts an import on a Cloud cell and the owner then disconnects that app
- **THEN** the import runs on for one hour at most, and it stops before its next batch when another app of the owner cancels it

#### Scenario: Another app continues a paused import

- **WHEN** a Cloud import paused at its deadline, and another app of the owner continues it with a live login
- **THEN** the job runs on from the same row for one more hour at most

### Requirement: An import job outlives its access token

Outside Cloud mode, an access session's own expiry SHALL NOT end an import job. In its place, an expiring access session SHALL require its refresh-token family to be active for the same client. A session without an expiry SHALL be revalidated without a family check.

#### Scenario: The access token ends and the login stays

- **WHEN** outside Cloud mode, the access token that started an import expires while its refresh-token family is active for the same client
- **THEN** the next batch runs

#### Scenario: The refresh family ends too

- **WHEN** outside Cloud mode, the access token has expired and its refresh-token family is no longer active
- **THEN** the next batch commits no row, and the job pauses with `authority_lost`

### Requirement: A login that is not valid pauses the import job

A job SHALL pause with `authority_lost` when the login check of its server fails, or when its source release or target authority ends. Outside Cloud mode, logout, revocation, refresh-token reuse, a generation change, a disallowed identity and a client mismatch each fail that check. On a Cloud cell none of them reaches a running job. Only an explicit continuation from the same principal SHALL resume a job paused with `authority_lost`.

#### Scenario: The target authority ends

- **WHEN** the caller loses access to the target collection while its job runs
- **THEN** the next batch commits no row and the job pauses with `authority_lost`, until the same principal continues it

### Requirement: An unreadable session store delays an import job

If the session store cannot be read, the job SHALL take the host-local `store_unavailable` pause without committing a batch, and retry on a later tick on a bounded backoff.

#### Scenario: The store answers again

- **WHEN** the session store answers again after a `store_unavailable` pause
- **THEN** a later tick continues the job from its checkpoint, with no continuation from the owner

## MODIFIED Requirements

### Requirement: An import job runs while the login that started it stays valid

Before each batch and at commit, an import job outside Cloud mode SHALL revalidate its bound origin session with every check that request validation applies: status, issuer and audience, the bound client, identity, generation and structural validity. "A Cloud job rests on its stored login between requests" says what a Cloud job checks. A job whose origin stays valid SHALL NOT pause at a fixed window.

#### Scenario: A long import outlives its first access token

- **WHEN** an owner starts an import with an expiring access session whose batches take longer than that token's lifetime, and the owner's login stays valid
- **THEN** the job runs to `complete` with no continuation, and every batch revalidated the origin before it committed

#### Scenario: Ending the login stops the job at the next batch

- **WHEN** outside Cloud mode, the owner logs out, the refresh family is revoked, the refresh token is reused, the generation changes or the identity is disallowed while a job runs
- **THEN** the next batch refuses without advancing the checkpoint, the job pauses with `authority_lost`, and a continuation from a current login of the same principal resumes it from the same row

#### Scenario: A session without an expiry runs through

- **WHEN** a local-ingress owner, or an OAuth session issued without offline access, starts an import that runs longer than one hour
- **THEN** the job runs to `complete` while that session stays active, and revoking the session pauses it with `authority_lost`

#### Scenario: An unreadable session store is not a revocation

- **WHEN** the session store cannot be read during a batch's revalidation
- **THEN** the job pauses as `store_unavailable` without advancing the checkpoint, retries on a bounded backoff, and a later tick continues it once the store answers

#### Scenario: Another principal cannot continue the job

- **WHEN** a different principal sends a continuation for a paused job
- **THEN** the continuation refuses, exactly as before this change
