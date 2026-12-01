## ADDED Requirements

### Requirement: Maps responses serve the registers of the touched domains

Unless `EXOMEM_ACTIVATION_PROFILES=off`, each maps response SHALL carry `domain_registers`, with one register for each domain whose profile the response serves.
A register SHALL list up to eight keys tied to the domain or its ancestors, each with its registry name, and a `keys_omitted` count.
The block SHALL read registry data only, and a change to `vocabulary-topics` SHALL reach the next maps response.

#### Scenario: A turn about dentistry carries its specialised vocabulary

- **WHEN** a turn touches `dentistry`, whose profile the response serves, and its parent `health` has three relations and one entity type tied to it
- **THEN** `domain_registers` lists those four keys for `dentistry`, ordered by registry and then key, each with its registry name, and `keys_omitted` is 0

### Requirement: The register block fits within its own budget

All registers together SHALL fit whole keys within the vault's `budgets.domain_registers_max_chars`.
That budget SHALL be a vault-owned activation convention, as the profile budgets are. Its shipped default SHALL be 1200, the default of `budgets.domain_profile_max_chars`, and it SHALL accept a whole number in 0..8000.
The block SHALL have its own bound. It SHALL neither reduce the request's `max_chars` nor count in `budget.used_chars`.

#### Scenario: Registers leave the turn's allowance whole

- **WHEN** the same turn is compiled once with registers and once without them
- **THEN** the map, the turn slice, the task candidates and `budget.used_chars` are the same

### Requirement: Registers are session context

A response SHALL send a register's keys only when the caller's continuity token does not record that register's current generation.
Otherwise the register entry SHALL be `unchanged`, with its generation and no keys, and it SHALL spend no register budget.
The continuity token SHALL carry the generations of at most sixteen most recently served registers, a bound of their own, separate from the sixteen profile slots. It SHALL decode register entries by the same rules as profile entries.

#### Scenario: A later turn in the same domain repeats no register

- **WHEN** the caller already received the current `dentistry` register
- **THEN** the next dentistry turn marks it `unchanged` and spends no register budget

#### Scenario: A new tie sends the register again

- **WHEN** an agent ties a relation to `health` after the caller received the `dentistry` register
- **THEN** the next dentistry turn sends the register `ready` with its new generation

### Requirement: The start-of-turn hook renders the registers

The hook SHALL render served domain registers outside its render ceiling, as it renders the domain profiles.
The hook's own cap SHALL equal the largest `domain_registers_max_chars` that a vault may set.
The hook SHALL keep held registers through the continuity token and SHALL keep no separate state file for them.

#### Scenario: A real service packet renders whole registers

- **WHEN** the hook renders the maps response of a served vault with a `dentistry` register under a tight render ceiling
- **THEN** the register's keys appear whole, and the map and turn context keep their own ceiling
