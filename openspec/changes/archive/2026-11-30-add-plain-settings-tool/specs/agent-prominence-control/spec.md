## MODIFIED Requirements

### Requirement: Agent-accessible prominence selection

The system SHALL let an authenticated user inspect and change the Off, Light, Balanced or Maximal level, identity-wide or per context. Over MCP this is `memory_settings`, guarded by the revision the server recorded at the session's last show. REST and the CLI keep one inspect, set and clear operation that requires the inspected revision. Inspect SHALL be read-only and SHALL report each saved value, the detected context and the effective level.

#### Scenario: Each level survives a new request
- **WHEN** an authenticated user inspects and sets any supported level
- **THEN** a subsequent bootstrap for the same principal and vault reports that level and its contract without a service restart

#### Scenario: A stale update cannot overwrite a later choice
- **WHEN** a set uses a revision older than the currently stored preference, copied by a REST or CLI caller or recorded by the server at an MCP show
- **THEN** it is refused without changing the preference and asks the caller to inspect again

#### Scenario: Invalid selection has no side effects
- **WHEN** a caller supplies an unsupported level, an unsupported context or invalid action arguments
- **THEN** the operation reports an input error without writing preference state

#### Scenario: A context value is set and cleared under one revision
- **WHEN** an authenticated user sets Balanced for the coding context with the inspected revision and later clears the coding context with the new revision
- **THEN** the identity-wide value is untouched by both operations, the clear leaves no coding value and clearing an absent context reports no mutation

#### Scenario: An existing client keeps its three-argument set
- **WHEN** a REST or CLI client sets a level with only the action, level and expected revision
- **THEN** the identity-wide value changes and no context value is created or changed

#### Scenario: Set and clear return the result
- **WHEN** a set or a clear succeeds on any surface
- **THEN** the reply carries the resulting effective level; on REST and the CLI it also carries the durable revision
