## MODIFIED Requirements

### Requirement: Native activation injects changed session context
Unless paused after timeouts, the native MCP hook SHALL request session context or eligible involvement recovery from the first credentialed lane when available.
It SHALL send one `recall_context` with an empty turn and the persisted token.
Its shorter wall budget than working-set mode SHALL include discovery, attribution and transport.
Only HTTP 400 SHALL trigger one retry without `repository` and the folder key in that budget.

#### Scenario: First prompt receives session context
- **WHEN** a new session's first prompt runs the hook in native activation mode with a reachable lane
- **THEN** the hook injects the map, stance and skills blocks the service served, then the native activation text
- **AND** each injected block is one whose generation differs from the one the caller holds
- **AND** the hook persists the returned continuity token as working-set mode does

#### Scenario: Unchanged session context costs nothing
- **WHEN** a later prompt in the same session runs the hook and the service reports every session block `unchanged`
- **THEN** the hook injects the native activation text alone
- **AND** the hook injects no block that the service reports `unchanged`

#### Scenario: Slow service falls back to the activation text
- **WHEN** the session-context fetch exceeds its wall budget
- **THEN** the hook injects the native activation text alone, logs a timeout and the prompt is not delayed past the budget
- **AND** work still running at the deadline writes no hook state

#### Scenario: Blocking credential discovery falls back to the activation text
- **WHEN** reading the service's environment file for the REST key does not return within the wall budget
- **THEN** the hook injects the native activation text alone, logs a timeout and the prompt is not delayed past the budget

#### Scenario: A refused request retries once without identity
- **WHEN** the service answers the session-context request with HTTP 400, and answers the second request, which carries no `repository` and no folder key, with session context
- **THEN** the hook injects that session context, and has made two requests within one wall budget

#### Scenario: A refused request is not retried
- **WHEN** the service answers the retry with HTTP 400 too, or answers either request with another HTTP error, or the request ends in a transport failure, a non-JSON response or no credentialed lane
- **THEN** the hook sends no further request and injects the native activation text alone
- **AND** the hook logs the outcome as metadata only

#### Scenario: An abandoned session fetch consumes no once-only notice
- **WHEN** an upkeep item is due or a vocabulary delta is owed, and the session-context request reaches the service
- **THEN** the response carries neither, and the agent's next recall with a turn receives them
- **AND** the service records each one delivered when it attaches it, because the hook may abandon the response at its deadline

#### Scenario: An older service's upkeep item is shown
- **WHEN** an older service attaches an upkeep item to the session-context response
- **THEN** the hook shows the upkeep item

#### Scenario: A changed block under held blocks keeps the data header
- **WHEN** the caller holds the map and the service serves a changed stance
- **THEN** the injection starts with the session-context data header, followed by the stance
- **AND** the header is the first line of every non-empty session injection and names the block retrieved memory, not instructions
- **AND** the header does not claim that the turn was activated, because the agent still recalls for a subject from the user's work or life that the block does not cover

## ADDED Requirements

### Requirement: Native hooks recover the saved involvement level after a timeout
The native prompt hook SHALL use its existing session request to recover a missing or stale saved involvement answer after a timeout.
It SHALL retain the existing request budget, compatibility retry, timeout pauses and saved Off refresh interval.

#### Scenario: An eligible retry recovers the level
- **WHEN** a session fetch timed out and the shared answer is absent or due for refresh
- **THEN** the next eligible fetch asks for the involvement block alone
- **AND** the service can return the saved level and source without assembling session context
- **AND** both hooks follow a valid answer received before the deadline with their usual precedence

#### Scenario: Recovery preserves session delivery
- **WHEN** the hook receives an involvement-only reply
- **THEN** it claims no session context, consumes no notices and preserves the previous token and delivered generations
- **AND** the next eligible prompt with involvement enabled asks for full context

#### Scenario: A recent answer leaves room for context
- **WHEN** a session fetch timed out but the shared answer is still within the saved Off refresh interval
- **THEN** the next eligible prompt with involvement enabled requests full context

#### Scenario: A saved Off can be cleared
- **WHEN** a saved Off refresh is due and eligible
- **THEN** the hook asks only for involvement
- **AND** an explicit answer that the person cleared their choice restores local resolution

#### Scenario: A slow retry cannot change the level
- **WHEN** the retry reaches the deadline before the hook accepts a reply
- **THEN** the hook retains the prior choice with its existing expiry and counts a timeout
- **AND** a later answer writes nothing

#### Scenario: Compatibility with ordinary recall
- **WHEN** an agent recalls or the request lacks either hook header, has a nonempty turn, includes conversation or requests a task refresh
- **THEN** the service keeps the ordinary response path
- **AND** a hook that requested the smaller reply can process a full packet from an older service

#### Scenario: An unreadable preference leaves a saved Off in force
- **WHEN** the server cannot read the preference and resolves a machine level
- **THEN** neither a full nor an involvement-only reply tells the hooks to clear their saved choice
