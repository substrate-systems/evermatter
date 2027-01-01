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
- **AND** the session-start entry prints the profile from its own answer, and says how many lines it leaves out and on which page they are

#### Scenario: The entry ends before it printed
- **WHEN** the profile entry ends before its print is done
- **THEN** no record says that the profile was printed, and the session-start entry prints it

#### Scenario: Both entries finish together
- **WHEN** neither entry can see that the other printed the profile
- **THEN** the profile may appear twice, and it is never left out

#### Scenario: The level and the lane decide first
- **WHEN** the activation mode is not native, the prominence level is `off`, the nudge is disabled, or no credentialed lane exists
- **THEN** the profile entry sends no request, prints nothing and exits at once

### Requirement: A missed profile comes with the next prompt

When a start's profile request failed, ended at its budget or was answered `unavailable`, the hook SHALL ask once more with the session's next prompt, within one hour and three seconds of waiting, and SHALL print the profile in what room the prompt's context has. It SHALL ask at most once for each such start, and never for a helper of the session.

#### Scenario: The machine was busy at the start
- **WHEN** the start's request ends without an answer and the service answers the next prompt's request
- **THEN** that prompt's context holds the profile, a log row says that an owed profile was printed, and later prompts make no such request

#### Scenario: The service stays slow
- **WHEN** the second request brings no profile either
- **THEN** the prompt goes on without a word about it, and no later prompt waits for it

#### Scenario: The start was answered
- **WHEN** the start printed a profile, or the service said that there is none or that profiles are off
- **THEN** no prompt asks for it

### Requirement: The printed profile names its page once and hides no gap

The profile entry's text SHALL carry no reference on a line and SHALL name each profile page once. It SHALL stay within `HOOK_CONTEXT_MAX_CHARS`, counted as the client counts it.

#### Scenario: Lines are missing
- **WHEN** the service or the client's cap cut lines, or some could not be read
- **THEN** the text says how many of how many lines are shown, how many could not be read, and which page holds them

#### Scenario: There is no profile
- **WHEN** the reply has `state` `none`
- **THEN** the hook prints one line: no profile was found for this folder's work
- **AND** for `unavailable` it says that the profile could not be read, and for `off` it prints nothing but the warning that the access file cannot be read, when the reply holds it

### Requirement: The profile entry is registered where a service can answer

In native activation mode the installer SHALL register one `--session-profile` entry on `SessionStart` for Claude and for Codex, with no matcher and a timeout of 10 s, and it SHALL remove it when it installs another mode. No plugin edition SHALL register it.

#### Scenario: The installer runs twice
- **WHEN** the installer runs twice for one client in native activation mode
- **THEN** settings hold exactly one `--session-profile` entry beside the `--session-start` entry

#### Scenario: Another mode is installed
- **WHEN** the installer runs for the same client in another mode
- **THEN** settings hold no `--session-profile` entry

### Requirement: Each start's profile is counted

Each run of the profile entry that had a lane SHALL write one `session profile` log row, also when it printed nothing, but none when the state is `off` and the reply holds no warning. The row SHALL hold the outcome (`complete`, `cut`, `none`, `unavailable`, `off`, `timeout`, `no_path` or `failed`), the shown, live and unreadable lines of the first bound product, and the milliseconds from its first statement until the answer was held. The row SHALL hold no domain, label, reference or text. A count that was not read SHALL be null.

#### Scenario: A start whose profile was never read
- **WHEN** a session starts and the profile request times out
- **THEN** its row has the outcome `timeout` and null for each count

#### Scenario: A page holds a broken line
- **WHEN** every readable line was shown and one unit of the page has a parser error
- **THEN** the outcome is `cut`
