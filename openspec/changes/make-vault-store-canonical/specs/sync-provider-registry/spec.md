## ADDED Requirements

### Requirement: A vault with its own coordinator is an exception to folder evidence

For a vault that brought its own coordinator, sync evidence on the vault's folder SHALL
count only for the step that moves its pages into the store. Evidence on the state
directory SHALL always count. Every other vault SHALL keep the rules of this spec.

#### Scenario: A vault with its own coordinator gets a sync tool
- **WHEN** a vault that brought its own coordinator lives under a declared sync folder
- **THEN** custody of its store is verified
- **AND** a move of its pages into the store refuses and names the folder
