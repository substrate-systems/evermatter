## MODIFIED Requirements

### Requirement: The broker returns the origin's signals and keeps no copy

For direct origin fetches, the broker SHALL return the origin status and the allow-listed headers `Retry-After`, `cf-mitigated`, `WWW-Authenticate`, `tdm-reservation`, `tdm-policy`, `Content-Type` and `Content-Length`, on success and on failure. For those fetches it SHALL keep no copy after the cell pulls the bytes and SHALL share no copy between cells.

#### Scenario: An origin throttles through the broker
- **WHEN** an origin answers a broker fetch with 429 and `Retry-After`
- **THEN** the cell receives the status and the header and reports `failed` with `retry_after_ms`

## ADDED Requirements

### Requirement: The Cloud supplier route is off until enabled

The Cloud broker SHALL call a caption supplier only for a cell listed by the operator. A disabled cell or a cell with no trusted account mapping SHALL save the link as a citation and make no supplier request.

#### Scenario: An unlisted cell saves a video
- **WHEN** a Cloud cell outside the enabled list saves a supported video link
- **THEN** the cell saves the link and the broker makes no supplier call

### Requirement: Cloud video parts use the same Source contract

The Cloud route SHALL file details and existing captions with their source and retrieval time. It SHALL use the normal caption and discussion part states. It MUST NOT request a recording, translation or speech recognition.

#### Scenario: The supplier finds no captions
- **WHEN** the supplier confirms that a public video has no caption track
- **THEN** the cell keeps the link and its details and states that captions are unavailable

#### Scenario: The person requests the discussion
- **WHEN** an enabled cell requests comments or replies
- **THEN** the cell returns or files the requested part and states its coverage
- **AND** a save that requests neither part makes no comments or replies call

### Requirement: The Cloud broker reuses confirmed public parts

The broker SHALL persist reusable public parts with retrieval times and pagination state. It MUST NOT put unlisted, private or unknown material or account activity in the public store. Each cell SHALL retain its own access rules and provenance.

#### Scenario: Another cell asks for the same part
- **WHEN** a second authorised cell requests a fresh public part that the broker already holds
- **THEN** the broker uses the stored part with its original provenance and spends no supplier credits

#### Scenario: A requester extends a discussion
- **WHEN** a requested discussion has a stored next cursor
- **THEN** the broker reuses the saved pages and continues from that cursor within the requested limit

#### Scenario: Visibility cannot be confirmed
- **WHEN** a supplier result cannot be identified as public
- **THEN** no shared cache entry is written and no other account can read that result

### Requirement: A durable reservation bounds each paid call

The broker SHALL reserve the largest possible charge before a paid request. The reservation SHALL count against the billing account's configured monthly allowance, the fleet allowance and the balance floor. The broker SHALL preserve reservations and confirmed charges across a restart.

#### Scenario: Parallel cells share an account limit
- **WHEN** two cells for one billing account request the last available credit at the same time
- **THEN** only one request can reserve the credit and call the supplier

#### Scenario: A provider response is lost
- **WHEN** a paid call is sent but no charge can be confirmed
- **THEN** its reservation remains visible and the broker does not retry the same paid call automatically

### Requirement: An allowance stop preserves a valid save

When a paid part cannot be fetched within the configured account or fleet bounds, the cell SHALL keep the link and any parts it can return. It SHALL name the missing part and the reason. The broker SHALL notify the operator once per fleet stop.

#### Scenario: The account has used its monthly allowance
- **WHEN** a requested part needs a paid call and the billing account has reached its limit
- **THEN** the call saves or returns the link and reports the usage and reset date without charging the account

#### Scenario: The supplier balance is unknown
- **WHEN** the broker cannot prove that the configured floor still holds
- **THEN** it makes no paid request and an enabled cell can still use fresh public parts or save the link
