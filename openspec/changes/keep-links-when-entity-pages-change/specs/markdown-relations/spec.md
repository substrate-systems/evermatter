## REMOVED Requirements

### Requirement: Bare connections state no relation

**Reason**: Refusing the whole creation lost the entity along with the untyped link.
**Migration**: Replaced by "A bare entity connection is left out", which keeps the entity and names the left-out entry.

## ADDED Requirements

### Requirement: A bare entity connection is left out

Entity creation SHALL leave out a bare `connections` entry that resolves to another entity page, and SHALL still create the entity.
The response SHALL name each left-out entry before its other warnings, with the specific relations that fit the pair and the edit that adds the chosen relation to the new page.
It SHALL write every other bare `connections` entry as a prose link on the entity page, so it records a mention and no relation.
Each entry SHALL name exactly one link target.

#### Scenario: A bare connection between two people is left out
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** the entity is created without a link to that person, and the response names the left-out entry, the relations that fit two people, and the edit that adds one

#### Scenario: A bare connection to a note still commits
- **WHEN** a person entity is created with `connections` naming a compiled note
- **THEN** the entity is created with a prose link to that note and no `## Relations` bullet for it

#### Scenario: An entry that packs two links is refused
- **WHEN** one `connections` entry holds two wikilinks
- **THEN** the creation is refused with an invalid-link error and no entity page is written
