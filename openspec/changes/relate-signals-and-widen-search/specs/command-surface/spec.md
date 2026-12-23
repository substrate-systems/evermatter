## ADDED Requirements

### Requirement: The settings include the most categories per statement
`memory_settings` SHALL offer `categories_per_statement`: a whole number from 1 to 64, 32 by default. Any other value SHALL be refused with a message that names the range. The value SHALL be stored in one owner-scoped file under the owner's identity, so every client of the owner reads one value. A `reset` SHALL remove it, and readers SHALL then use the default. Show SHALL report the value and whether it is the default.

#### Scenario: Set the limit
- **WHEN** an agent calls `memory_settings` with `change` set to `{"categories_per_statement": 12}`
- **THEN** the setting is saved, and the next save refuses a new statement with 13 categories

#### Scenario: A value outside the range
- **WHEN** the change is `{"categories_per_statement": 65}`
- **THEN** it is refused, nothing changes, and the message names the range 1 to 64

#### Scenario: A reset returns the default
- **WHEN** the owner resets the settings
- **THEN** the value is removed, and show reports 32 as the default
