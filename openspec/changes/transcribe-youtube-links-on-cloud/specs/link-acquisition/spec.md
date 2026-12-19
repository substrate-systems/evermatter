## MODIFIED Requirements

### Requirement: The broker returns the origin's signals and keeps no copy

For direct origin fetches, the broker SHALL return the origin status and the allow-listed headers `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`, on success and on failure. For those fetches it SHALL keep no copy after the cell pulls the bytes and SHALL share no copy between cells.

#### Scenario: An origin throttles through the broker
- **WHEN** an origin answers a broker fetch with 429 and `Retry-After`
- **THEN** the cell receives the status and the header and reports `failed` with `retry_after_ms`

## ADDED Requirements

### Requirement: The Cloud supplier route is off until enabled

The Cloud broker SHALL call a caption supplier only for a cell listed by the operator and enabled by the hosted provider row. The broker SHALL require a valid supplier grant for the current cell incarnation, billing account, canonical item and requested parts. A disabled cell or a cell with no valid grant or trusted account mapping SHALL save the link as a citation and make no supplier request.

#### Scenario: An unlisted cell saves a video
- **WHEN** a Cloud cell outside the enabled list saves a supported video link
- **THEN** the cell saves the link and the broker makes no supplier call

#### Scenario: An account or cell binding has changed
- **WHEN** a supplier grant names an obsolete cell incarnation or account binding
- **THEN** the broker refuses supplier access before lookup, accounting or dispatch

#### Scenario: Stored cursor state names another thread
- **WHEN** the broker selects a cursor for requested replies and its stored scope names another thread
- **THEN** the broker refuses to use that cursor

### Requirement: Cloud video parts use the same Source contract

The Cloud route SHALL use the hosted defaults and requested-parts contract from `choose-video-text-parts`. It SHALL record the original route and retrieval time per part separately from filing time. It SHALL use the normal caption and discussion part states. It MUST NOT request a recording, translation or speech recognition.

#### Scenario: The supplier finds no captions
- **WHEN** the supplier confirms that a public video has no caption track
- **THEN** the cell keeps the link and its details and states that captions are unavailable

#### Scenario: The supplier cannot establish availability
- **WHEN** access is restricted or the supplier cannot tell why a part is missing
- **THEN** the cell states that reason and does not report a confirmed absence

#### Scenario: The person requests the discussion
- **WHEN** an enabled cell requests comments or replies
- **THEN** the cell returns or files the requested part and states its coverage
- **AND** a save that requests neither part makes no comments or replies call

#### Scenario: A first save requests only comments
- **WHEN** the authenticated cell has no video Source and the caller requests only comments
- **THEN** the grant permits the default words required to establish the Source and the requested discussion
- **AND** a later comments-only request for that Source does not fetch captions again

### Requirement: The Cloud broker reuses confirmed public parts

The broker SHALL persist reusable parts with fresh positive public proof, retrieval times and pagination state. That proof SHALL be required for cross-account cache reads, in-flight joins and continuations. It MUST NOT put unlisted, private or unknown material or account activity in the public store. Each cell SHALL retain its own access rules and provenance. Retention and cache capacity SHALL bound the data and its cursor state.

#### Scenario: Another cell asks for the same part
- **WHEN** a second authorised cell requests a fresh public part that the broker already holds
- **THEN** the broker uses the stored part with its original provenance and spends no supplier credits

#### Scenario: A requester extends a discussion
- **WHEN** a new same-link request asks for more discussion and the broker holds a next cursor for confirmed public pages of that item
- **THEN** the broker reuses the saved pages and continues from that cursor within the requested limit

#### Scenario: Visibility cannot be confirmed
- **WHEN** a supplier result cannot be identified as public
- **THEN** no shared cache entry is written and no other account can join that fetch or read the result

#### Scenario: A content notice arrives during a fetch
- **WHEN** an item is removed by a content notice while a fetch is active
- **THEN** the broker invalidates the shared item and prevents earlier work from republishing it

### Requirement: A durable reservation bounds each paid call

The broker SHALL reserve the largest possible charge before a paid request. The reservation SHALL count against the billing account's configured monthly allowance, the fleet allowance and the balance floor. The broker SHALL preserve reservations and confirmed charges across a restart.

#### Scenario: Parallel cells share an account limit
- **WHEN** two cells for one billing account request the last available credit at the same time
- **THEN** only one request can reserve the credit and call the supplier

#### Scenario: A provider response is lost
- **WHEN** a paid call is sent but no charge can be confirmed
- **THEN** its reservation remains visible and the broker does not retry the same paid call automatically

#### Scenario: A month changes with an unresolved charge
- **WHEN** the broker reconciles the provider balance after the month rolls over
- **THEN** it retains unresolved maximum charges against the balance floor unless proof accounts for them
- **AND** a later or reordered response cannot increase the balance bound during dispatch

### Requirement: An allowance stop preserves a valid save

When a paid part cannot be fetched within the configured account or fleet bounds, the cell SHALL keep the link and any parts it can return. It SHALL name the missing part and the reason. The broker SHALL notify the operator once per fleet stop.

#### Scenario: The account has used its monthly allowance
- **WHEN** a requested part needs a paid call and the billing account has reached its limit
- **THEN** the call saves or returns the link and reports the usage and reset date without charging the account

#### Scenario: The supplier balance is unknown
- **WHEN** the broker cannot prove that the configured floor still holds
- **THEN** it makes no paid request and an enabled cell can still use fresh public parts or save the link

### Requirement: Supplier work leaves origin capacity available

The broker SHALL bound outstanding supplier requests, waiters and cached bytes independently of direct origin capacity and the credit ledger. A supplier job SHALL finish or report the missing parts within the ordinary media-link response and job windows.

#### Scenario: A burst requests the same video
- **WHEN** supplier requests fill their queue and waiter allowance
- **THEN** excess requests keep the link and report the busy state
- **AND** origin acquisition can still admit work within its own bounds
