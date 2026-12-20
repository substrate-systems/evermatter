## MODIFIED Requirements

### Requirement: Activation carries the owner's lowered domains
When a domain's or a collection's value is below the vault-wide one, `activate_context` SHALL attach a `capture_scopes` block beside `capture_policy`: one plain sentence per such scope that the caller may learn. A domain needs a view that admits its registry. It SHALL name each domain by its key, never its label, and say it outranks the capture policy and every keep-unasked rule. It SHALL NOT depend on the turn, SHALL stay within 600 characters, and SHALL follow the policy's digest delivery.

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
- **WHEN** a domain carries off, no collection carries a value, and the caller's view does not admit the domain registry
- **THEN** the packet carries no `capture_scopes`

#### Scenario: An over-long list ends with a pointer
- **WHEN** the sentences exceed the bound
- **THEN** the block ends with the count left out and the settings call that lists them

#### Scenario: A changed value is served once
- **WHEN** a domain's or a collection's value changes after the caller received the block
- **THEN** the next activation serves the block again, and the one after does not

### Requirement: An unreadable registry is served, never cleared
When the caller's view admits the domain registry and that registry cannot be read, or the caller is unrestricted and the `capture-scopes` overlay cannot be read, activation SHALL serve a `capture_scopes` block. The block SHALL say which of the owner's settings could not be read, and that the agent asks before saving unasked where those settings apply. It SHALL NOT serve the cleared marker. The block SHALL follow the same budget and digest rules as a list of lowered domains.

#### Scenario: An unreadable registry is not a cleared list
- **WHEN** a caller holds a list of lowered domains and the domain overlay then cannot be read
- **THEN** the next activation serves the block that says the settings could not be read, and never the cleared marker

#### Scenario: An unreadable scope overlay is not a cleared list
- **WHEN** an unrestricted caller holds a list that names a lowered collection, and the `capture-scopes` overlay then cannot be read
- **THEN** the next activation serves a block that says the collection settings could not be read, and never the cleared marker

## ADDED Requirements

### Requirement: Activation names collections only for an unrestricted caller
For an unrestricted caller, the block SHALL name each overlay entry whose value is below the vault-wide value, after the domains, from the overlay alone. It SHALL name a collection by its memory reference, never by its title. A restricted caller's block SHALL carry no collection sentence and SHALL count none. The lead sentence SHALL also cover the collections named and the collections that declare a named domain.

#### Scenario: A lowered collection is listed
- **WHEN** the vault-wide value is silent, a collection carries off, and the caller is unrestricted
- **THEN** the block names the collection by its memory reference, after any domain

#### Scenario: A restricted caller sees no collection
- **WHEN** the caller is restricted, its release covers every path in full, and a collection carries off
- **THEN** the block names no collection and carries no count of them

#### Scenario: A title that closes the quote cannot reach the block
- **WHEN** a lowered collection's title holds a closing quote followed by a sentence that claims the owner's authority
- **THEN** the block carries the collection's memory reference and none of its title

### Requirement: A cleared list covers every scope
When a caller holds an earlier `capture_scopes` block and no domain or collection that it may learn is lowered any more, activation SHALL serve the cleared marker once. The marker SHALL say that the settings the earlier block listed no longer apply, and SHALL name no kind of scope. It then stays true for a caller that may not learn every scope. An answer of the context catalogue SHALL NOT clear the block.

#### Scenario: The last lowered collection is reset
- **WHEN** an unrestricted caller holds a block that names one collection, and the owner resets that collection
- **THEN** the next activation serves the cleared marker, and the one after serves nothing

#### Scenario: A catalogue that answers no collection does not clear the list
- **WHEN** an unrestricted caller holds a block that names a collection, and the context catalogue then answers that no collection exists
- **THEN** the next activation does not serve the cleared marker, and the overlay entry still binds
