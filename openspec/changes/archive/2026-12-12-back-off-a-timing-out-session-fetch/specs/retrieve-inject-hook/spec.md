## MODIFIED Requirements

### Requirement: Native activation injects changed session context
When the retrieve hook runs in native MCP activation mode and a credentialed REST lane exists, it SHALL fetch session context, unless the session's fetch is paused after timeouts, with one `recall_context` request to the first credentialed lane, sending an empty turn and the persisted continuity token, within a wall budget of its own that is smaller than the working-set packet's and covers credential discovery, attribution and the request, measured from the start of the fetch. After HTTP 400 it SHALL retry once without `repository` and the folder key, within the same budget, and send no other second request.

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

### Requirement: A timing-out session-context fetch backs off
After two consecutive session-context fetches of one session time out, the hook SHALL pause the session's fetch, start with a short pause that each further timeout doubles up to a ceiling, and end the pause on any outcome inside the wall budget or on a lifecycle event. A skipped prompt SHALL log `session=skipped` as metadata only and otherwise behave as a timeout.

#### Scenario: Two timeouts in a row pause the fetch
- **WHEN** two session-context fetches in a row of one session time out and the session's next prompt runs the hook within one minute of the second
- **THEN** the hook sends no request, logs `session=skipped` and injects the native activation text alone

#### Scenario: One try follows the pause, and an answer ends it
- **WHEN** one minute has passed since the second timeout and the session's next prompt runs the hook
- **THEN** the hook sends one request, and an answer inside the budget means every later prompt sends its request again

#### Scenario: Each further timeout doubles the pause up to ten minutes
- **WHEN** the try after a pause times out
- **THEN** the next pause is twice as long as the last one, and no pause is longer than ten minutes

#### Scenario: An answer between two timeouts keeps the fetch going
- **WHEN** one fetch times out, the next answers inside the budget, and the one after times out
- **THEN** the following prompt sends its request, because the timeouts were not in a row

#### Scenario: A compaction ends the pause
- **WHEN** a paused session is compacted and its next prompt runs the hook
- **THEN** the hook sends its request

#### Scenario: A clock set back holds nothing
- **WHEN** the last recorded timeout is dated in the future
- **THEN** the session's next prompt sends its request
