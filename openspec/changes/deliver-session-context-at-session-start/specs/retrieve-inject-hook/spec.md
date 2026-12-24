## ADDED Requirements

### Requirement: The hook delivers session context at session start
For Claude Code and Codex in native MCP activation mode with a credentialed lane, the retrieve hook SHALL run on every `SessionStart` source. It SHALL send the session fetch with no continuity token, join it against `SESSION_START_BUDGET_SECONDS` (7 s), and print the capture policy and then the served blocks as `SessionStart` context.

#### Scenario: A session starts with its session context
- **WHEN** a session starts and the service answers the session fetch within 7 s
- **THEN** the hook prints `additionalContext` with `hookEventName` `SessionStart`
- **AND** the capture policy text comes first, then the session-context data header and the blocks
- **AND** the hook stores the returned continuity token and generations, as a prompt fetch does
- **AND** the hook logs one `session start` row with the outcome

#### Scenario: A slow service injects nothing at session start
- **WHEN** the session fetch does not answer within the budget
- **THEN** the hook prints nothing, writes no block state, and exits within the budget
- **AND** the session's prompt back-off record does not change

#### Scenario: The person's level holds at session start
- **WHEN** the prominence level is `off`, or `EVERMATTER_RETRIEVE_NUDGE_DISABLE` is set
- **THEN** the hook sends no request and prints nothing
- **AND** when the fetch itself stores a saved `off`, the hook prints nothing

#### Scenario: No service costs no wait
- **WHEN** no credentialed lane exists
- **THEN** the hook sends no request, prints nothing, and exits without waiting for the budget

### Requirement: The installer registers the session-start entry
In native activation mode, for Claude and for Codex, the installer SHALL register the retrieve hook on `SessionStart` with no matcher, the `--session-start` flag in `command` and `commandWindows`, and a `timeout` of 10 s. The installer SHALL tell this entry apart from the other retrieve entries by that flag, and it SHALL remove the entry when it installs another mode.

#### Scenario: Each client gets one session-start entry
- **WHEN** the installer runs twice for Claude or for Codex in native activation mode
- **THEN** settings hold exactly one retrieve-hook `SessionStart` entry with `--session-start`, beside the refresh and checkpoint entries
- **AND** the hook check reports the entry as configured

#### Scenario: Another mode removes the entry
- **WHEN** the installer runs for the same client in working-set mode after a native activation install
- **THEN** settings hold no `--session-start` entry

### Requirement: Session context fits the client's limit with the goals first
The retrieve hook SHALL render session context with the goals first and the skills last. For a session fetch it SHALL keep its whole `additionalContext` within `HOOK_CONTEXT_MAX_CHARS` (10,000, counted in characters on Claude Code and in UTF-8 bytes on Codex), cutting parts in a fixed order and closing with one line when any was cut. Until only the registers and the goals are left, a cut context SHALL name the listed skills, up to a fixed bound, and count the rest.

#### Scenario: Parts give way in a fixed order
- **WHEN** the session context would exceed the cap
- **THEN** the parts give way in this order, each measured against every part still shown: the skills' descriptions, the agenda, the stance by whole lines, the map down to its floor, the upkeep, the skills' names, the registers, and last the profile lines
- **AND** the session block ends with one line that says `recall_context` serves it all

#### Scenario: A long skills list does not push the goals out of view
- **WHEN** the served session context with every skill would exceed the cap
- **THEN** the hook's `additionalContext` stays within the cap and holds every domain profile line and the whole map
- **AND** the skills are named on one line, those whose descriptions fit are listed below it in order, and the closing line follows

#### Scenario: Other blocks over the cap give way before the goals
- **WHEN** the stance and the map alone would push the context over the cap
- **THEN** the context stays within the cap, holds the profile lines and the closing line, and on a prompt still ends with the native activation text

#### Scenario: The goals come first
- **WHEN** the service serves domain profiles, a stance, skills and a map
- **THEN** the profile lines come before the stance, the stance before the map, and the map before the skills

## MODIFIED Requirements

### Requirement: Native activation injects changed session context
Unless the session's fetch is paused after timeouts, the native MCP hook SHALL request session context or eligible involvement recovery from the first credentialed lane when available.
It SHALL send one `recall_context` with an empty turn and the persisted token.
Its wall budget, smaller than working-set mode's and measured from the start of the fetch, SHALL include discovery, attribution and transport.
Only HTTP 400 SHALL trigger one retry without `repository` and the folder key in that budget.

#### Scenario: First prompt receives session context
- **WHEN** a new session's first prompt runs the hook in native activation mode with a reachable lane, and no session-start fetch delivered session context
- **THEN** the hook injects the map, stance and skills blocks the service served, then the native activation text
- **AND** each injected block is one whose generation differs from the one the caller holds
- **AND** the hook persists the returned continuity token as working-set mode does

#### Scenario: A session start already delivered the session context
- **WHEN** the first prompt follows a session-start fetch that injected session context
- **THEN** the prompt fetch sends the token that the session-start fetch stored
- **AND** the hook injects the native activation text and no block that the service reports `unchanged`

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
