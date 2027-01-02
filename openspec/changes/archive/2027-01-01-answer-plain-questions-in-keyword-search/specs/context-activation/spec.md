## ADDED Requirements

### Requirement: A recall that did not finish never reads as absence

When a recall ran out of time or could not read part of memory, found no lead and kept nothing from an earlier recall, `user_summary` SHALL open by saying that memory did not finish searching and cannot say whether it holds this. `user_summary` SHALL name `search_memory` with the names or key words in the message as the next call, and so SHALL `next_action`, in place of `task_refresh`. A search that finished SHALL keep the plain sentence for no match.

#### Scenario: The deadline cuts a recall before it finds a lead

- **WHEN** a message matches only the text of one page, and the deadline arrives before task context is built
- **THEN** `user_summary` opens with "Memory did not finish searching" and does not say that nothing matches
- **AND** `next_action` points at `search_memory`

#### Scenario: A cut recall that found a lead

- **WHEN** the deadline cuts a recall that already found a lead
- **THEN** `user_summary` names the lead and `next_action` keeps `task_refresh`

#### Scenario: A finished search finds nothing

- **WHEN** a recall searched all of memory and found no lead
- **THEN** `user_summary` says that nothing in the part of memory that was searched matches

### Requirement: An unfinished recall keeps the moves that are not about leads

When a recall did not finish and found no lead, `next_action` SHALL keep a method reset, a review-due stance, a selected method and the catalogue's `skill_check`. `user_summary` SHALL still name `search_memory`.

#### Scenario: Another part failed on the turn that receives the catalogue

- **WHEN** a recall finds no lead, lists the skill catalogue, and an optional block other than task context, positions or topic profiles is unavailable
- **THEN** `user_summary` names `search_memory` and `next_action` stays `skill_check`
