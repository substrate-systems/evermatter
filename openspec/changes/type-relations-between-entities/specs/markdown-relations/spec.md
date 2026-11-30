## ADDED Requirements

### Requirement: Bare connections between two people meet the plain-link barrier

Entity creation SHALL send the plain links that bare `connections` render through the same barrier as any other added relation.
A refused creation SHALL write no entity page, and its retry route SHALL be a `relations` item.
It takes precedence over "Entity creation can author typed relations": bare `connections` render as plain links only to targets for which the plain-link predicate allows one.

#### Scenario: A bare connection between two people is refused
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** the creation is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, its retry route is a `relations` item, and no entity page is written

#### Scenario: A bare connection to a note still commits
- **WHEN** a person entity is created with `connections` naming a compiled note
- **THEN** the entity is created with a plain-link bullet to that note
