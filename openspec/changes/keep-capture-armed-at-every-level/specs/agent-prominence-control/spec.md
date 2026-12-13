## ADDED Requirements

### Requirement: Bootstrap teaches the settings route that the surface offers

Bootstrap SHALL teach the inspect/set route that the served command set actually offers: the agent-accessible operation when it is served, otherwise the custom-instructions route, and never a command-line route.

#### Scenario: A surface that serves the operation is told to use it
- **WHEN** bootstrap is served through a descriptor that includes the agent-accessible operation
- **THEN** the guidance names that operation as the inspect and set route

### Requirement: A prominence change keeps level meanings and identity scope

Changing prominence MUST NOT alter the four levels' existing meanings, compute policy or authority ceilings. Cross-client persistence SHALL be promised only for the same canonical identity and vault/state root; local-owner and OAuth identities SHALL remain distinct.

#### Scenario: Two identities keep their own levels
- **WHEN** a local-owner identity and an OAuth identity on the same vault each save a different level
- **THEN** each identity's later requests resolve its own saved level

### Requirement: Hook-capable clients are told what their hooks read

Where the detected client resolves to the coding context, bootstrap and every arm of the agent-accessible operation SHALL serve a hook-cadence statement. It SHALL name what the hooks resolve from: the operator environment, then the saved level, then the client machine's configuration file. It SHALL say that only hooks installed in MCP activation mode receive the saved level. Every other surface SHALL serve no such statement.

#### Scenario: Hooks that cannot receive the saved level are named
- **WHEN** a client in the coding context inspects its settings
- **THEN** the hook-cadence statement says that only hooks installed in MCP activation mode receive the saved level

### Requirement: The retrieve hook's own session fetch carries a saved level

When the retrieve hook makes its own session fetch in the coding context, every answer with room for it SHALL carry a `hook_cadence` block: the level and its source for a saved preference, and no level for a configuration or default level. Other requests, an operator environment and an unreadable record SHALL carry none.

#### Scenario: A session that already held the block is told a changed level
- **WHEN** one session's hook fetch received `maximal`, another session's fetch then stored `light`, and the person saves `maximal` again
- **THEN** the first session's next hook fetch carries `maximal`

#### Scenario: An agent's own recall gets no hook block
- **WHEN** an agent calls the recall command with a saved level in force
- **THEN** the activation packet carries no `hook_cadence` block

#### Scenario: A level that is not a saved preference is never carried
- **WHEN** the resolved level comes from the machine configuration or the default
- **THEN** the hook's session fetch carries a `hook_cadence` block that names no level and says that no saved level is in force

#### Scenario: An operator environment or an unreadable record sends no block
- **WHEN** the resolved level comes from the service's operator environment or from an unreadable preference record
- **THEN** the hook's session fetch carries no `hook_cadence` block

#### Scenario: A conversation client gets no hook block
- **WHEN** a request in the conversation context receives an activation packet
- **THEN** the packet carries no `hook_cadence` block

### Requirement: Client hooks resolve their level from the stored saved level

Each hook SHALL resolve its level from the operator environment, then the level that a `hook_cadence` block stored, then the machine configuration file, then its default. A failed fetch SHALL NOT clear the stored level; a `none` block or a day without renewal SHALL end it. The Stop hook SHALL make no network call to resolve its level.

#### Scenario: A saved level reaches the hooks
- **WHEN** a person's saved level is `maximal`, the operator environment and the machine configuration set no level, and the prompt hook's session fetch returns a packet
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: The operator environment still wins
- **WHEN** the operator environment sets `light` and the stored level is `maximal`
- **THEN** both hooks resolve `light`

#### Scenario: A hook that never reached the service keeps today's resolution
- **WHEN** no level was ever stored for the client
- **THEN** the hooks resolve from the environment, then the machine configuration, then the default

#### Scenario: A cleared saved level stops outranking the machine configuration
- **WHEN** the stored level is `maximal`, the machine configuration says `light`, and the prompt hook's next session fetch says that no saved level is in force
- **THEN** the hooks drop the stored level and run at `light`

#### Scenario: A stored level that no fetch renewed for a day stops outranking the configuration
- **WHEN** the stored level is `maximal`, no fetch has renewed it for more than one day, and the machine configuration says `light`
- **THEN** both hooks resolve `light`

#### Scenario: A stored Off still lets a later level arrive
- **WHEN** the stored level is `off` and the person then saves `light`
- **THEN** a prompt hook session fetch within five minutes stores `light`, and the hooks run at `light`

#### Scenario: A stored Off asks at most once every five minutes
- **WHEN** the stored level is `off` and the hook home received it less than five minutes ago
- **THEN** the prompt hook injects nothing and makes no session fetch

## MODIFIED Requirements

### Requirement: Consistent contract projection and guidance

Bootstrap, workflow effective capture, the delegation envelope and the activation capture-policy block SHALL use the same effective request preference, and SHALL derive every statement of capture authority from the same resolved gate rather than from the level alone, so the served contract and the delegation envelope can never disagree about whether this agent may write unasked.

#### Scenario: Saved Off disables proactive capture in every request projection
- **WHEN** a user selects Off and then resolves a workflow and bootstraps
- **THEN** both responses prohibit proactive capture while explicit user requests remain available

#### Scenario: The served contract and the envelope agree about proactive capture
- **WHEN** any engagement block is served, at any level and under the unreadable-record floor
- **THEN** the contract's effective capture and the delegation envelope's proactive capture class state the same permission

#### Scenario: Current conversation adopts the new contract
- **WHEN** an agent successfully sets a preference
- **THEN** the result contains the effective contract for immediate use and later bootstrap reports the same selection

#### Scenario: Hook-capable client is told what the hooks read
- **WHEN** a client in the coding context bootstraps, or inspects, sets or clears a preference through the agent-accessible operation
- **THEN** the engagement block states that the hooks resolve from the operator environment, then the saved level, then that client machine's configuration file
- **AND** it states that only hooks installed in MCP activation mode receive the saved level, and that the command-line route on that machine sets the configuration file, which a saved level outranks

#### Scenario: A client without hooks is told nothing about hook cadence
- **WHEN** a client in the conversation context bootstraps
- **THEN** the engagement block carries no hook-cadence statement

#### Scenario: Hookless surface is told a route it can take
- **WHEN** bootstrap is served through a descriptor that excludes the agent-accessible operation
- **THEN** the guidance names the custom-instructions route and does not name a command-line route

#### Scenario: The activation block states the same permission as the envelope
- **WHEN** an activation packet carries a `capture_policy` block, at any level, under an envelope override and under the unreadable-record floor
- **THEN** the block's disposition equals the delegation envelope's proactive capture class in the same request scope
- **AND** the block's `link_acceptance`, when it carries one, equals the delegation envelope's link acceptance class in the same request scope
