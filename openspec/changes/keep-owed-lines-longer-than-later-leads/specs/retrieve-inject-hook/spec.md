# Retrieve Inject Hook Specification

## ADDED Requirements

### Requirement: Session context gives up the standing lines last

When the session context exceeds the client's cap, the hook SHALL give up its parts in this order, by whole rendered lines: the skills list, the agenda, the map down to its floor, the upkeep line, the registers, the stance, the profiles. The skills list SHALL come back only into room that is left after every other part. The hook SHALL say that session context was left out.

#### Scenario: A long agenda and a long map

- **WHEN** the session context is over the cap and holds an agenda, a map, a stance and a project's profile
- **THEN** the agenda goes first and the map shortens to its floor, while the stance and the profile stay whole

#### Scenario: The stance goes directly before the profiles

- **WHEN** the context is still over the cap without the agenda, the map's cut part, the upkeep line and the registers
- **THEN** stance lines go before any profile line

### Requirement: The kept token names no standing block that the hook showed in part

Before the hook saves a packet's continuity token, it SHALL take out the field of the stance, the domain profiles or the domain registers when the packet held lines of that block and the hook did not show all of them. The other fields SHALL stay as the service sent them. When the hook cannot take a field out, it SHALL keep the previous token. The map SHALL keep its own rule, and the skills list SHALL be exempt. The hook's own record of a held stance SHALL follow the same rule.

#### Scenario: A stance shown in part is sent again

- **WHEN** the hook showed two of three stance lines and the whole map, and the next request returns the token that the hook kept
- **THEN** the packet holds the stance with all three lines, not `unchanged`, and the map is `unchanged`

#### Scenario: A profile shown in part is sent again

- **WHEN** the hook gave up the last line of a project's profile, and the next request about that project returns the kept token
- **THEN** the packet holds that profile with all its lines

#### Scenario: Everything was shown

- **WHEN** the hook showed the stance, the profiles and the registers whole
- **THEN** it keeps the token as the service sent it, and the next request finds them `unchanged`

#### Scenario: A token that the hook cannot read

- **WHEN** the hook showed a stance in part and cannot decode the packet's token
- **THEN** it keeps the previous token, so the next request receives the stance again

#### Scenario: The cap never fits the standing blocks

- **WHEN** a client's cap is smaller than the stance and the profiles together, on every prompt
- **THEN** each request receives the cut block again with all its lines, and the hook shows again what fits, within the same cap, and says that session context was left out
- **AND** the hook sends no further request and keeps no record of what it cut
