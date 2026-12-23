## ADDED Requirements

### Requirement: The installer matches the retrieve hook's flagged entries by script and flag
The installer SHALL tell the retrieve script's entries on a shared event apart by their flags, and SHALL decide that it owns an entry by the script name and the flag alone, never by the other arguments.

#### Scenario: A mode switch under another hook home removes the session-start entry
- **WHEN** the hooks are installed in native mode under one hook home, and then in a mode without a session-start entry under another
- **THEN** the settings hold no session-start entry of the first install
