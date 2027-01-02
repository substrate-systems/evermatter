## MODIFIED Requirements

### Requirement: The agenda is read first
The agenda block SHALL follow `positions`, `standing_rules` and `matching_lines` and precede every other block. `user_summary` SHALL carry one line of
the agenda's counts. The compact reply SHALL keep the agenda, including its warming and unavailable states.
The hook SHALL shorten unchecked details before dropping known counts. If only a status line fits, the hook SHALL
still say whether the agenda is incomplete or unavailable.

#### Scenario: Order and summary
- **WHEN** a recall carries positions, standing rules, matching lines, an agenda and a map
- **THEN** the agenda follows the positions, the standing rules and the matching lines, precedes the map, and `user_summary` carries its counts

## ADDED Requirements

### Requirement: The summary names what the message names first
When `user_summary` names leads, it SHALL name leads that the message itself names, those with `match: named`, before other leads. The leads' order in their blocks and the count in the summary SHALL NOT change. When no lead was found and a matching line is shown, the summary SHALL name that line's page and SHALL NOT say that nothing matches.

#### Scenario: A named page behind other leads
- **WHEN** a recall finds four leads, and the message names the fourth
- **THEN** the summary counts four leads and names that page first

#### Scenario: Only a profile line
- **WHEN** a recall finds no lead and shows one matching line of a domain profile
- **THEN** the summary names that profile's page as the one lead
