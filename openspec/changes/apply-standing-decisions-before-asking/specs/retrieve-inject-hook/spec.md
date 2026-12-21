## ADDED Requirements

### Requirement: The installer matches the retrieve hook's flagged entries by script and flag
The installer SHALL tell the retrieve script's entries on a shared event apart by their flags, and SHALL decide that it owns an entry by the script name and the flag alone, never by the other arguments.

#### Scenario: A reinstall under another hook home leaves one session-start entry
- **WHEN** the hooks are installed in native mode under one hook home and again under another
- **THEN** the settings hold one session-start entry
