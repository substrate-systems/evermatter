## ADDED Requirements

### Requirement: The hook sends a repository key

The hook's attribution SHALL carry `repository` when the session's directory is inside a git repository whose config names an `origin` remote: sha256 over a fixed label and the normalised remote, cut to 24 hex characters.
The hook SHALL read files only, never start a subprocess, never send the remote, and never fail the prompt over a derivation failure.
Its `workspace` key SHALL come from the derivation that the service uses for a folder binding.

#### Scenario: Two clones of one remote share the key
- **WHEN** the hook runs in two clones or worktrees whose `origin` is `git@github.com:Acme/Atlas.git` and `https://github.com/acme/atlas`
- **THEN** both send the same `repository`
- **AND** the normalised remote is the host and path, in lower case, with no scheme, credentials or `.git` suffix

#### Scenario: No origin, no key
- **WHEN** the hook runs outside a repository, or in one without an `origin` remote
- **THEN** the attribution carries no `repository`

#### Scenario: A bound folder matches the key the hook sends
- **WHEN** the service binds an absolute folder path and the hook runs in that folder
- **THEN** the hook's `workspace` equals the key the service listed

## MODIFIED Requirements

### Requirement: Native activation injects changed session context
When the retrieve hook runs in native MCP activation mode and a credentialed REST lane exists, it SHALL fetch session context with one `recall_context` request to the first credentialed lane, sending an empty turn and the persisted continuity token, within a wall budget of its own that is smaller than the working-set packet's and covers credential discovery, attribution and the request, measured from the start of the fetch. After HTTP 400 it SHALL retry once without `repository` and the folder key, within the same budget, and send no other second request.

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
