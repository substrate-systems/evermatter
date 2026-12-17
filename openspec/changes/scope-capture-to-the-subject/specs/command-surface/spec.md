## ADDED Requirements

### Requirement: Settings name each domain's saving value
`memory_settings` SHALL list every domain that carries its own saving-without-asking value, marking a key that no longer resolves, a value on a deprecated entry (naming its replacement) and a value above the vault-wide one as not in force. `change` with a `domain` SHALL validate it against the registry and write through the registry save; `reset` with a domain SHALL remove its value. An agent's own vocabulary save SHALL NOT set a domain's saving value.

#### Scenario: A domain is set to ask first
- **WHEN** the owner changes saving without asking to advisory for the domain `health`
- **THEN** the domain entry carries advisory, the registry keeps the change in its history, and the show reply lists "health: ask first"

#### Scenario: An unknown domain is refused
- **WHEN** the owner names a domain the registry does not hold
- **THEN** nothing changes and the reply names the closest registered domains

#### Scenario: An agent vocabulary save cannot set it
- **WHEN** an agent's vocabulary save adds `proactive_capture` to a domain entry
- **THEN** the save is refused and names `memory_settings`
