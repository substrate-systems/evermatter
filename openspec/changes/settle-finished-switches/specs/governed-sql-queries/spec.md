## MODIFIED Requirements

### Requirement: The SQL mode can be turned off

The owner SHALL be able to disable SQL with `collections.sql_queries`. When disabled, `sql` and `describe` SHALL return `QUERY_UNAVAILABLE` with the setting and how to enable it.

Where strict SQLite names and verified worker limits are present, SQL SHALL default to on for a personal install and for a Cloud cell, which serves one owner from its own process and volume. SQL SHALL default to off in a Hosted cell, also one that carries the Cloud marker.

#### Scenario: Managed defaults

- **WHEN** a Hosted cell runs without an explicit SQL opt-in
- **THEN** the service keeps SQL off

#### Scenario: Cloud default

- **WHEN** a Cloud cell whose platform has the verified limits runs without a SQL setting
- **THEN** its owner can run a governed SQL query without configuring the mode

#### Scenario: A statement passes a limit in a Cloud cell

- **WHEN** a statement in a Cloud cell runs past the wall-clock bound, or needs more memory than its worker may hold
- **THEN** the service ends the worker process, removes its temporary files and returns `QUERY_COST_LIMIT`

#### Scenario: Local default

- **WHEN** a supported personal installation has no SQL setting and the installed checks have passed
- **THEN** the caller can run a governed SQL query without configuring the mode

#### Scenario: Unreadable settings

- **WHEN** the configuration is invalid, unreadable or a symbolic link with no target
- **THEN** SQL stays off and the JSON grammar still works

#### Scenario: A settings write meets unreadable settings

- **WHEN** the configuration is unreadable and the owner or an agent changes any machine setting
- **THEN** the write is refused before any setting in the call changes, the file keeps its bytes and SQL stays off

#### Scenario: The refusal names the cause

- **WHEN** an agent sends a statement or a settings change while the configuration is unreadable
- **THEN** the refusal says that the configuration file cannot be read and that the owner repairs it, without the file's path

#### Scenario: Turned off

- **WHEN** the owner turns `collections.sql_queries` off and an agent sends a statement
- **THEN** the call returns `QUERY_UNAVAILABLE`, which names the setting, and JSON-grammar queries still run
