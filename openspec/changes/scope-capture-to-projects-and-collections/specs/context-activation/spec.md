## MODIFIED Requirements

### Requirement: Activation carries the owner's lowered domains
When a domain, a project or a collection carries a `proactive_capture` value below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such scope that the caller's view admits. It SHALL name each domain by its key, never its label, and say it outranks the capture policy and every keep-unasked rule. It SHALL NOT depend on the turn, SHALL stay within 600 characters, and SHALL follow the policy's digest delivery.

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
- **WHEN** a domain carries off, no project or collection carries a value, and the caller's view does not admit the domain registry
- **THEN** the packet carries no `capture_scopes`

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: A changed value is served once
- **WHEN** a domain's, a project's or a collection's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not

### Requirement: An unreadable registry is served, never cleared
When the caller's view admits the domain registry and that registry cannot be read, or admits the `capture-scopes` overlay and that overlay cannot be read, activation SHALL serve a `capture_scopes` block. The block SHALL say which of the owner's settings could not be read, and that the agent asks before saving unasked where those settings apply. It SHALL NOT serve the cleared marker. The block SHALL follow the same budget and digest rules as a list of lowered scopes.

#### Scenario: An unreadable registry is not a cleared list
- **WHEN** a caller holds a list of lowered domains and the domain overlay then cannot be read
- **THEN** the next activation serves the block that says the settings could not be read, and never the cleared marker

#### Scenario: An unreadable scope overlay is not a cleared list
- **WHEN** a caller with full release holds a list that names a lowered project, and the `capture-scopes` overlay then cannot be read
- **THEN** the next activation serves a block that says the project and collection settings could not be read, and never the cleared marker

## ADDED Requirements

### Requirement: Activation names a lowered project or collection only for a caller that may see it
The system SHALL admit the `capture-scopes` overlay only to a caller with full release, as it admits the project registry. The block SHALL name a lowered project only when the caller's view admits the overlay and the project registry. It SHALL name a lowered collection only when the caller's view admits the overlay and sees the collection's manifest path. The block SHALL count no scope that it does not name for this caller.

#### Scenario: A restricted caller sees neither
- **WHEN** the caller has a restricted release, and a project and a collection carry off
- **THEN** the block names neither and carries no count of them

### Requirement: Activation names a project by its key and a collection by its reference
The block SHALL name a project by its key and a collection by its record reference. When the context catalogue holds the collection, the block SHALL add its title as quoted data on one line, without line-breaking or control characters, and cut to 60 characters. The block SHALL list domains, then projects, then collections. It SHALL say that it outranks the keep-unasked rules for the projects and collections that declare a subject it names.

#### Scenario: A lowered project and collection are listed
- **WHEN** the vault-wide value is silent, the project `client-x` carries advisory, the collection titled "Reading list" carries off, and the caller has full release
- **THEN** the block names `client-x`, then the collection by its reference and quoted title, after any domain

#### Scenario: A title cannot carry instructions across lines
- **WHEN** a lowered collection's title holds several lines of text
- **THEN** the block carries its title as one quoted line of at most 60 characters with no line break
