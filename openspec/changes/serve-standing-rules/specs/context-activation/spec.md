## MODIFIED Requirements

### Requirement: The agenda is read first
The agenda block SHALL follow `positions` and `standing_rules` and precede every other block. `user_summary` SHALL carry one line of
the agenda's counts. The compact reply SHALL keep the agenda, including its warming and unavailable states.
The hook SHALL shorten unchecked details before dropping known counts. If only a status line fits, the hook SHALL
still say whether the agenda is incomplete or unavailable.

#### Scenario: Order and summary
- **WHEN** a recall carries positions, standing rules, an agenda and a map
- **THEN** the agenda follows the positions and the standing rules, precedes the map, and `user_summary` carries its counts
