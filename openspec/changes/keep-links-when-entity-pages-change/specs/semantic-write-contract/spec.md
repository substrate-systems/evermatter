## ADDED Requirements

### Requirement: A page changes kind in one move

`files.move` SHALL accept `fields`, the frontmatter values that change with the move. It SHALL judge the moved page under those values at the new path, with the same contract as a commit to that path. A move with `fields` SHALL keep the page's identity and SHALL rewrite links to the page as any move does. A preview SHALL refuse every move that its commit refuses. A refusal for a page whose kind does not fit its folder SHALL name this call as the way to change kind across folders.

#### Scenario: A profile note becomes a person entity
- **WHEN** a profile note under Notes is moved to the people folder with `fields` `type: entity` and `entity_type: person`
- **THEN** the page is at the new path as a person entity with its old identity, and a link to it from another page resolves to the new path

#### Scenario: A move without the new kind is refused
- **WHEN** the same profile note is moved to the people folder without `fields`
- **THEN** the preview and the commit refuse it alike, and the refusal names `files.move` with `fields` as the way to change its kind

#### Scenario: Fields that the new kind refuses
- **WHEN** a move sets `fields` that the destination's kind does not accept
- **THEN** the preview and the commit refuse it alike and nothing moves
