## ADDED Requirements

### Requirement: The settings include the store's category limit
`memory_settings` SHALL show and change `categories_per_statement`, the store's limit of categories per statement: a whole number from 1 to 64, 32 by default. Any other value SHALL be refused naming the range. Only a caller with owner write authority SHALL change it.

#### Scenario: Set the limit
- **WHEN** the owner's agent calls `memory_settings` with `change` set to `{"categories_per_statement": 12}` and a reason
- **THEN** `_Schema/unit-limits.yaml` holds 12, the reply says every page derives again, and the next save refuses a new statement with 13 categories

#### Scenario: A value outside the range
- **WHEN** the change is `{"categories_per_statement": 65}`
- **THEN** it is refused, nothing changes, and the message names the range 1 to 64

### Requirement: The category limit is kept for the whole store
A change of `categories_per_statement` SHALL be kept for the whole store in `_Schema/unit-limits.yaml`, with a reason, a snapshot of the replaced bytes and a `log.md` entry, and its reply SHALL say that every page derives again. A `reset` SHALL remove the file, and the store SHALL then use the default.

#### Scenario: Every client reads one value
- **WHEN** the owner sets the limit to 12 from one client
- **THEN** a second client of the same store, and a copy of the vault restored on another machine, read 12

#### Scenario: A reset returns the default
- **WHEN** the owner resets the settings
- **THEN** the file is removed, and show reports 32 as the default
