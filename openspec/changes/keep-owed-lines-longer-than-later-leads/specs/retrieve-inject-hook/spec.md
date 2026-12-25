# Retrieve Inject Hook Specification

## ADDED Requirements

### Requirement: Session context gives up the standing lines last

When the session context exceeds the client's cap, the hook SHALL give up its parts in this order, by whole rendered lines: the skills list, the agenda, the map down to its floor, the upkeep line, the registers, the stance, the profiles. The skills list SHALL come back only into room that is left after every other part. The hook SHALL say that session context was left out. A stance or profile that the hook shows only in part SHALL NOT be recorded as held.

#### Scenario: A long agenda and a long map

- **WHEN** the session context is over the cap and holds an agenda, a map, a stance and a project's profile
- **THEN** the agenda goes first and the map shortens to its floor, while the stance and the profile stay whole

#### Scenario: The stance goes directly before the profiles

- **WHEN** the context is still over the cap without the agenda, the map's cut part, the upkeep line and the registers
- **THEN** stance lines go before any profile line

#### Scenario: A stance shown in part is sent again

- **WHEN** the hook showed two of three stance lines
- **THEN** it does not record the stance as held, and the context says that some of it was left out
