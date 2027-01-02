## ADDED Requirements

### Requirement: Background upkeep runs unless it is switched off

The Dreamer SHALL run when neither `EVERMATTER_DREAMER` nor the config key `dreamer` is set. The values `off` and `paused` SHALL stop it, and a value that is none of `on`, `off` and `paused` SHALL read as `off`.

#### Scenario: Nobody set it

- **WHEN** a service starts with no setting for the Dreamer
- **THEN** the Dreamer runs under its usual gates and budgets

#### Scenario: A person switched it off

- **WHEN** the config file holds `off`
- **THEN** no worker thread starts and no sidecar is written

#### Scenario: A misspelt value

- **WHEN** the setting holds `of`
- **THEN** the Dreamer does not run
