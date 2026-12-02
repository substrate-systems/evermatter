## ADDED Requirements

### Requirement: Owner-marked role phrases name the entity that holds the role

For the vault owner only, recall SHALL treat an owner marker followed by a role form, or a form the vault marks bare, as a spelled name of each entity holding that role, matched on the existing alias path. One holder SHALL resolve, and several holders SHALL each be only partial on the role alone. Role phrases SHALL never feed link or egress name matching.

#### Scenario: The owner names a relative by role

- **WHEN** the owner's turn says "my mother caught a cold on her trip" and exactly one entity holds the role `mother`
- **THEN** that entity resolves with `exact_alias` and the retrieval carry runs no query

#### Scenario: Someone else's relative never resolves

- **WHEN** the turn says "her mother" or "my friend's mother"
- **THEN** no entity resolves from the role form

#### Scenario: Several holders stay leads

- **WHEN** the owner says "my sister" and two entities hold the role `sister`
- **THEN** neither resolves on the role alone and the turn does not abstain

#### Scenario: A caller who is not the owner

- **WHEN** a caller who is not the vault owner says "my mother"
- **THEN** no entity resolves from the role form
