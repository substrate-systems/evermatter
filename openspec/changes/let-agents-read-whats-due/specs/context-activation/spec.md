## ADDED Requirements

### Requirement: The agenda names the call for the rows it does not hold
When the agenda's counts hold an item whose row the block does not show, the block SHALL carry `read_all`: the call, as
the caller's tools spell it, that serves every row. `read_all` SHALL take no room from a dated row or from
`agreed_undated`: its own size is added to the block's limit. Python and the read engine SHALL make the same block.

#### Scenario: A small recall
- **WHEN** a recall asks for so few characters that the agenda holds its counts and no row
- **THEN** the block holds `read_all` with the tool `query_plan_items` and `due` set to `all`

#### Scenario: Every row is shown
- **WHEN** the block shows a row for each item that it counts
- **THEN** the block holds no `read_all`

### Requirement: A reply that cuts the agenda still names the call
A reply that cuts the block's dated rows to fit SHALL add it. The shortest form of a reply SHALL have it only where
the room is left, so that no recall is refused for it.

#### Scenario: The reply cuts the block
- **WHEN** the block showed every row, and the reply cuts its rows to make room for what the turn needs
- **THEN** the block in the reply holds `read_all`, unless the shortest form has no room for it
