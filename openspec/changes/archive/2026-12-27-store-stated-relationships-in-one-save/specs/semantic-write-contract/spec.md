## MODIFIED Requirements

### Requirement: Compact observations refuse other relations whole

A compact `add_observation` that carries any relation outside that rule SHALL refuse as a whole with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`, SHALL name the admitted kinds, and SHALL write nothing. An update of a rich unit that omits `kind` keeps its kind and SHALL refuse the same way, so it never moves the unit's relations to the page. An update that sends `keep_omitted` SHALL instead keep the unit's rich kind and commit the relations on the unit.

#### Scenario: A relation that is no source citation still needs a rich kind

- **WHEN** a compact observation carries a relation without the `sources` behaviour, such as a supersession, or one whose core relation does not bind the `sources` field, such as `evidenced_by`
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`, names the admitted kinds, and writes nothing

#### Scenario: A source link to a note that is no captured material still needs a rich kind

- **WHEN** a compact observation carries a `derived_from` link to an ordinary note
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND` and writes nothing

#### Scenario: A mixed call does not half-apply

- **WHEN** a compact observation carries one liftable and one non-liftable relation
- **THEN** the call refuses and neither the unit nor the page frontmatter changes

#### Scenario: A rich unit edited without its kind keeps its relations on the unit

- **WHEN** an agent updates a rich unit that carries a `derived_from` relation, sends the relation again and omits `kind`
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND` and the page is unchanged

#### Scenario: Ending one link of a rich unit does not need its kind again

- **WHEN** an agent edits a claim with `edit_note`, `until` and a new list of links, and omits `kind`
- **THEN** the claim keeps its kind, holds exactly the links that were sent, and carries its end
