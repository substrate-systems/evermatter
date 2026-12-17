## ADDED Requirements

### Requirement: Settings name each subject's saving value
`memory_settings` SHALL list every domain and collection that carries its own saving-without-asking value, marking a key that no longer resolves and a value above the vault-wide one as not in force. `change` with a `subject` SHALL validate its key against its registry and write through that subject's registry or manifest save; `reset` with a subject SHALL remove its value. No other write SHALL set a subject's value.

#### Scenario: A domain is set to ask first
- **WHEN** the owner changes saving without asking to advisory for the domain `health`
- **THEN** the domain entry carries advisory, the registry keeps the change in its history, and the show reply lists "health: ask first"

#### Scenario: An unknown domain is refused
- **WHEN** the owner names a domain the registry does not hold
- **THEN** nothing changes and the reply names the closest registered domains
