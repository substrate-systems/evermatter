## ADDED Requirements

### Requirement: Activation carries the owner's lowered subjects
When a domain or collection carries a `proactive_capture` value below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such subject that the caller's release decision admits. The block SHALL NOT depend on the turn, SHALL be built without walking the vault, SHALL be bounded to 600 characters, and SHALL follow the capture policy's digest delivery under its own digest.

#### Scenario: A lowered domain is listed
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** the packet carries `capture_scopes` saying health asks first, and `capture_policy` is unchanged

#### Scenario: A withheld collection stays out
- **WHEN** a collection carries off and the caller cannot read it
- **THEN** `capture_scopes` does not name it

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: Unreadable collection values are named
- **WHEN** the collection catalogue is unavailable
- **THEN** `capture_scopes` says collection values could not be read

#### Scenario: A changed value is served once
- **WHEN** a subject's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not
