## ADDED Requirements

### Requirement: Activation carries the owner's lowered domains
When a domain carries a `proactive_capture` value below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such domain, when the caller's view admits the domain registry. The block SHALL NOT depend on the turn, SHALL be built from the domain registry snapshot, SHALL be bounded to 600 characters, and SHALL follow the capture policy's digest delivery under its own digest.

#### Scenario: A lowered domain is listed
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** the packet carries `capture_scopes` saying health asks first, and `capture_policy` is unchanged

#### Scenario: A caller without the domain registry gets no list
- **WHEN** a domain carries off and the caller's view does not admit the domain registry
- **THEN** the packet carries no `capture_scopes`

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: A changed value is served once
- **WHEN** a domain's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not
