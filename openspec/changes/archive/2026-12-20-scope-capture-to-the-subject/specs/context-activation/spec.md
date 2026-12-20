## ADDED Requirements

### Requirement: Activation carries the owner's lowered domains
When a domain carries a `proactive_capture` value below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such domain, when the caller's view admits the domain registry. It SHALL name each domain by its key, never its label, and say it outranks the capture policy and every keep-unasked rule. It SHALL NOT depend on the turn, SHALL stay within 600 characters, and SHALL follow the policy's digest delivery.

#### Scenario: A lowered domain is listed
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** the packet carries `capture_scopes` saying health asks first and that it outranks the capture policy, and `capture_policy` is unchanged

#### Scenario: An MCP-only caller reads the list in the compact reply
- **WHEN** an MCP client with no hooks calls `activate_context` without asking for the full reply, and `health` carries advisory
- **THEN** the compact reply carries `capture_scopes` at its top level, not under `diagnostics`

#### Scenario: A label cannot reach the block
- **WHEN** an agent's own vocabulary save sets the label of `health` to several lines of text
- **THEN** the block names `health` by its key and carries none of the label

#### Scenario: A caller without the domain registry gets no list
- **WHEN** a domain carries off and the caller's view does not admit the domain registry
- **THEN** the packet carries no `capture_scopes`

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: A changed value is served once
- **WHEN** a domain's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not

### Requirement: An unreadable registry is served, never cleared
When a caller's view admits the domain registry and the registry cannot be read, activation SHALL serve a `capture_scopes` block that says the owner's subject settings could not be read and that the agent asks before saving unasked. It SHALL NOT serve the cleared marker. The block SHALL follow the same budget and digest rules as a list of lowered domains.

#### Scenario: An unreadable registry is not a cleared list
- **WHEN** a caller holds a list of lowered domains and the domain overlay then cannot be read
- **THEN** the next activation serves the block that says the settings could not be read, and never the cleared marker
