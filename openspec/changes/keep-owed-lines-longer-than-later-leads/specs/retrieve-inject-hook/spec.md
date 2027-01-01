# Retrieve Inject Hook Specification

## ADDED Requirements

### Requirement: Session context gives up the stance after what a session gets again

When the session context exceeds the client's cap, the hook SHALL give up its parts in this order, by whole rendered lines: the skills' descriptions, the agenda, the map down to its floor, the upkeep line, the stance, the skills' names, the registers, the profiles. The descriptions SHALL come back only into room that is left after every other part. The hook SHALL say that session context was left out.

#### Scenario: A long agenda and a long map

- **WHEN** the session context is over the cap and holds an agenda, a map, a stance and a project's profile
- **THEN** the agenda goes first and the map shortens to its floor, while the stance and the profile stay whole

#### Scenario: The stance goes directly before the skills' names

- **WHEN** the context is still over the cap without the skills' descriptions, the agenda, the map's cut part and the upkeep line
- **THEN** stance lines go, from the end, before the line with the skills' names, any register and any profile line

### Requirement: The kept token names no standing block that the hook showed in part

Before the hook saves a packet's token, it SHALL take out the field of each standing block (the stance, the profiles, the registers) of which the packet held lines that the hook did not show, and of the skills when a skill's name was cut. A profile SHALL count as shown when `--session-profile` printed all its lines of the packet at this start. When it cannot take a field out, it SHALL keep the previous token. The map keeps its own rule. The hook's record of a held stance SHALL follow this rule.

#### Scenario: A stance shown in part is sent again

- **WHEN** the hook showed two of three stance lines and the whole map, and the next request returns the token that the hook kept
- **THEN** the packet holds the stance with all three lines, not `unchanged`, and the map is `unchanged`

#### Scenario: Many skills beside a cut stance

- **WHEN** the hook cut a line of the stance and names of skills, and showed the map
- **THEN** the next request receives the stance and the skills again, and the map is `unchanged`

#### Scenario: A profile shown in part is sent again

- **WHEN** the hook gave up the last line of a project's profile, and the next request about that project returns the kept token
- **THEN** the packet holds that profile with all its lines

#### Scenario: Everything was shown

- **WHEN** the hook showed the stance, the profiles and the registers whole
- **THEN** it keeps the token as the service sent it, and the next request finds them `unchanged`

#### Scenario: The other entry printed the profile

- **WHEN** `--session-profile` printed the project's profile, `--session-start` therefore leaves it out and shows all other blocks, and the next prompt returns the kept token
- **THEN** the token still names the profiles, and the profile does not come again
- **AND** when the session-start entry cut the stance, only the stance comes again

#### Scenario: The other entry printed only a part of the profile

- **WHEN** `--session-profile` printed one of the profile's three lines, or one of the lines changed after it printed them
- **THEN** `--session-start` keeps the profile with all its lines, and the token names the profiles only where it shows them all

#### Scenario: The packet only names the profile

- **WHEN** `--session-profile` printed a line of the profile, and the packet of `--session-start` holds no line of it and names it in `omitted`
- **THEN** `--session-start` still names the profile with its page

#### Scenario: A token that the hook cannot read

- **WHEN** the hook showed a stance in part and cannot decode the packet's token
- **THEN** it keeps the previous token, so the next request receives the stance again

#### Scenario: The cap never fits the standing blocks

- **WHEN** a client's cap is smaller than the stance and the profiles together, on every prompt
- **THEN** each request receives the cut block again with all its lines, and the hook shows again what fits, within the same cap, and says that session context was left out
- **AND** the hook sends no further request and keeps no record of what it cut
