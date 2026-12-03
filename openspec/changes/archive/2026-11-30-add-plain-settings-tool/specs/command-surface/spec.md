## ADDED Requirements

### Requirement: One plain settings tool

The surface SHALL list `memory_settings`. With no arguments it SHALL return `user_summary`, each setting with its current value, a one-sentence meaning, its other choices and where it applies, and a `state` part in plain sentences that each name the call that acts on them. `change` SHALL set settings and `reset` SHALL restore defaults. A change SHALL reply with the show reply after the change. The settings SHALL be declared once, in one catalogue.

#### Scenario: Show
- **WHEN** an agent calls `memory_settings` with no arguments
- **THEN** the reply leads with `user_summary` and lists involvement, notices, saving without asking, link suggestions and structure suggestions with their values and meanings
- **AND** it carries no revision hash, receipt id or protocol text

#### Scenario: Change
- **WHEN** an agent calls `memory_settings` with `change` set to `{"involvement": "light"}`
- **THEN** the involvement level is light for the applicable context, and the reply shows the new values

#### Scenario: A notice change records why
- **WHEN** an agent sets a notice family to quiet through `memory_settings`
- **THEN** the disposition is recorded with reason `intentional` and the agent's why text, through the triage setter

#### Scenario: Change and reset together
- **WHEN** a call carries both `change` and `reset`
- **THEN** it is refused, nothing is changed, and the message says to send them separately

### Requirement: Settings changes need no copied guard

A `memory_settings` change SHALL be checked against the values the server last showed in the same conversation. A stale change SHALL be refused with the current values and a `retry`, and nothing SHALL change. With no earlier show in the conversation, the change SHALL apply to current values and report what it replaced.

#### Scenario: Stale change
- **WHEN** the involvement level changed after this conversation's last show, and the agent then changes it
- **THEN** the change is refused, the reply shows the current values, and `retry` repeats the call

### Requirement: The state part reports what Evermatter is doing

The `state` part SHALL report saves still queued or held, items waiting for review, uploads not yet saved, and whether memory is current, each from its existing producer. A part that cannot be read SHALL say so, and SHALL NOT report zero for something it could not count.

#### Scenario: A queued save
- **WHEN** a write was queued because the Records store was busy
- **THEN** the state part says one save is waiting and names the call that checks it

#### Scenario: An unreadable part
- **WHEN** the review queue cannot be read
- **THEN** the state part says that waiting review items could not be counted

### Requirement: Scattered settings operations leave the doors

`settings.inspect`, `settings.set`, `settings.clear`, `review.set_family` and `review.set_envelope` SHALL NOT be door operations. A call to one SHALL refuse with a `retry` that names `memory_settings` and its matching arguments. REST, the CLI and the hooks SHALL keep their grouped commands. Governance decisions SHALL NOT be settings.

#### Scenario: An old operation name
- **WHEN** an agent calls `manage_memory` with operation `settings.set`
- **THEN** it is refused, nothing changes, and `retry` names `memory_settings` with `change`
