## RENAMED Requirements

- FROM: `### Requirement: Agents never keep a shared secret`
- TO: `### Requirement: Agents keep a shared secret only on request`

## MODIFIED Requirements

### Requirement: Agents keep a shared secret only on request

The same texts SHALL ask the agent to keep a card number, security code, key or password that a shared file shows only when the user asks to keep it and the app allows it.

#### Scenario: A card photo is not kept

- **WHEN** a user shares a photo that shows a full card number and does not ask to keep it
- **THEN** the agent does not keep it
