## ADDED Requirements

### Requirement: Settings name each domain's saving value
`memory_settings` SHALL list every domain that carries its own saving-without-asking value and say why a value is not in force: above the vault-wide value, decided by a lower value on a parent (naming it), or a key the registry no longer resolves (saying how to reset it). A deprecated domain's value SHALL show as in force, with its replacement named.

#### Scenario: A domain is set to ask first
- **WHEN** the owner changes saving without asking to advisory for the domain `health`
- **THEN** the domain entry carries advisory, the registry keeps the change in its history, the reply says "Saving without asking in health is now advisory" and what it replaced, and the show lists `health` with the value `advisory` and its meaning

### Requirement: Settings change a domain's value only where it can take effect
`change` with a `domain` SHALL validate it against the registry snapshot and write through the registry save. It SHALL refuse a deprecated domain, naming the replacement, and a value above the vault-wide one, naming that value. `reset` with a domain SHALL remove its value, including on a key the registry no longer resolves.

#### Scenario: An unknown domain is refused
- **WHEN** the owner names a domain the registry does not hold
- **THEN** nothing changes and the reply names the closest registered domains

#### Scenario: A deprecated domain is refused
- **WHEN** the owner sets a value for a deprecated domain, with or without a value of its own
- **THEN** nothing changes and the reply names the replacement domain

#### Scenario: A value above the vault-wide one is refused
- **WHEN** the vault-wide value is advisory and the owner sets silent for a domain
- **THEN** nothing changes and the reply states the vault-wide value

#### Scenario: A stranded value can be reset
- **WHEN** the overlay holds a value on a key the registry no longer resolves and the owner resets it with that key
- **THEN** the value is removed and the show no longer lists the key

### Requirement: Settings name the domain that holds the value in force
Every `memory_settings` reply about a domain SHALL state the value that applies, from the resolver, and name the domain that holds it. A change SHALL refuse a value above the lowest value on the domain's chain (an ancestor's, or a deprecated predecessor's that flows to it), naming that domain. A reset SHALL name the domain whose value still applies, and SHALL stay allowed on a deprecated domain and on a value that could not be read.

#### Scenario: A replacement is set above its predecessor
- **WHEN** `health` is deprecated in favour of `wellbeing` and carries off, and the owner sets advisory for `wellbeing`
- **THEN** nothing changes and the reply says that `health` holds off for `wellbeing`

#### Scenario: A reset under a quieter parent
- **WHEN** the owner resets `therapy`, a child of `health` that carries advisory
- **THEN** the reply says that `health`'s advisory still applies

### Requirement: An agent's vocabulary save does not set a domain's saving value
An agent's own vocabulary save SHALL NOT set a domain's saving value; only the owner's settings path SHALL.

#### Scenario: An agent vocabulary save cannot set it
- **WHEN** an agent's vocabulary save adds `proactive_capture` to a domain entry
- **THEN** the save is refused and names `memory_settings`
