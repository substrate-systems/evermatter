## ADDED Requirements

### Requirement: The hook prints the product's profile on its own

At every `SessionStart` source, the retrieve hook with `--session-profile` SHALL ask the first credentialed lane for the session profile alone, within `SESSION_START_BUDGET_SECONDS`. It SHALL print it as `SessionStart` context as soon as it holds it, without waiting for the session fetch.

#### Scenario: The profile arrives before the session context
- **WHEN** the profile request answers while the session fetch is still running
- **THEN** the profile entry prints the profile and exits
- **AND** the session-start entry later prints its other blocks without the profiles of the printed domains

#### Scenario: The profile request brings nothing
- **WHEN** the service has no such path, or the request fails or times out
- **THEN** the profile entry prints nothing, and no lane or back-off record changes
- **AND** the session-start entry prints the profile from its own answer

#### Scenario: The entry ends before it printed
- **WHEN** the profile entry ends before its print is done
- **THEN** no record says that the profile was printed, and the session-start entry prints it

#### Scenario: Both entries finish together
- **WHEN** neither entry can see that the other printed the profile
- **THEN** the profile may appear twice, and it is never left out

#### Scenario: The level and the lane decide first
- **WHEN** the prominence level is `off`, the nudge is disabled, or no credentialed lane exists
- **THEN** the profile entry sends no request, prints nothing and exits at once

### Requirement: The printed profile names its page once and hides no gap

The profile entry's text SHALL carry no reference on a line and SHALL name each profile page once. It SHALL stay within `HOOK_CONTEXT_MAX_CHARS`, counted as the client counts it.

#### Scenario: Lines are missing
- **WHEN** the service or the client's cap cut lines, or some could not be read
- **THEN** the text says how many of how many lines are shown, how many could not be read, and which page holds them

#### Scenario: There is no profile
- **WHEN** the reply has `product` `unknown`
- **THEN** the hook prints one line: no profile was found for this folder's work
- **AND** for `pending` it says that a profile page could not be read yet

### Requirement: The profile entry is registered where a service can answer

In native activation mode the installer SHALL register one `--session-profile` entry on `SessionStart` for Claude and for Codex, with no matcher and a timeout of 10 s, and it SHALL remove it when it installs another mode. The self-hosted Claude Code plugin SHALL register the same entry. An edition whose hook has no route to a service SHALL NOT register it.

#### Scenario: The installer runs twice
- **WHEN** the installer runs twice for one client in native activation mode
- **THEN** settings hold exactly one `--session-profile` entry beside the `--session-start` entry

#### Scenario: The plugin runs without a local service
- **WHEN** the plugin finds no credentialed lane
- **THEN** the entry prints nothing and exits without waiting

### Requirement: Each start's profile is counted

After its print, the profile entry SHALL write one `session profile` log row with the shown and live lines, the unreadable lines, `product` and the milliseconds from its first statement until the print was done. The row SHALL hold no domain, label, reference or text. A count that was not read SHALL be null.

#### Scenario: A start whose profile was never read
- **WHEN** a session starts and the profile request brings nothing
- **THEN** no `session profile` row exists, and the start counts as unread from its `session start` row
