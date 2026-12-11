## ADDED Requirements

### Requirement: The settings include the owner's time zone
`memory_settings` SHALL offer `time_zone`. Its value SHALL be a zone name from the pinned IANA time zone data. Any
other value SHALL be refused with a message that names the expected form. The value SHALL be stored in one
owner-scoped file under the owner's identity, so every client of the owner reads one value. A `reset` SHALL remove
it. Without a value, readers that need a local date SHALL use the UTC date and say so.

#### Scenario: Set the zone
- **WHEN** an agent calls `memory_settings` with `change` set to `{"time_zone": "Europe/Tallinn"}`
- **THEN** the setting is saved, and the next agenda uses that zone's local date

#### Scenario: A wrong zone
- **WHEN** the change is `{"time_zone": "EET+2"}`
- **THEN** it is refused, nothing changes, and the message asks for a name such as `Europe/Tallinn`

#### Scenario: A reset forgets the zone
- **WHEN** the owner resets the settings
- **THEN** the zone is removed, and the next agenda uses the UTC date and says so
