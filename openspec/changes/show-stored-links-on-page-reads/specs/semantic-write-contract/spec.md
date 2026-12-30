## ADDED Requirements

### Requirement: Store mode keeps the relations of a compact observation on its unit

In store mode, a compact `add_observation` whose relations are not all source citations SHALL commit compact. The store SHALL keep each of its relations as a stored relationship of the unit, and the call SHALL lift none of them to the page. An update of a rich unit that omits `kind` SHALL keep the kind. A relation that the update sends as the unit's text writes it SHALL stay in the text. The store SHALL keep each other relation of the update as a stored relationship of the unit.

#### Scenario: A mixed call in store mode keeps each link in one place

- **WHEN** in store mode a compact observation carries a `derived_from` link to a saved Source and a `supports` link to a note
- **THEN** the observation commits compact, and the store holds both as stored relationships of the unit
- **AND** the page's `sources` and the Source's `ingested_into` do not change

#### Scenario: A rich unit edited without its kind in store mode

- **WHEN** in store mode an agent updates a rich unit whose text holds a `derived_from` relation, sends that relation as the text writes it and a `supports` relation to another page, and omits `kind`
- **THEN** the unit keeps its kind and its `derived_from` relation in the text
- **AND** the store holds the `supports` relation as a stored relationship of the unit

## MODIFIED Requirements

### Requirement: Rich-Kind Refusals Name The Governed Kinds

The core kinds pack SHALL include a `correction` kind, a unit that states the current view and
replaces an earlier unit. `COMPACT_RELATIONS_REQUIRE_RICH_KIND` and
`COMPACT_METADATA_REQUIRES_RICH_KIND` SHALL list the kind keys that the page's selected registry
admits, in their remediation. When the caller's `category` is itself an admitted kind key, the
remediation SHALL say to pass it as `kind`. The list SHALL come from the registry, so a vault kind
appears and no kind list lives in code.

#### Scenario: Links on a compact unit name the valid kinds
- **WHEN** in file mode `add_observation` sends links that are not all source citations, with no kind
- **THEN** it refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`, and the remediation lists the
  admitted kinds, `correction` among them

#### Scenario: as_of on a compact unit names the valid kinds
- **WHEN** `add_observation` sends `as_of` with `kind="observation"`, the compact kind
- **THEN** it refuses with `COMPACT_METADATA_REQUIRES_RICH_KIND`, and the remediation lists the
  admitted kinds

#### Scenario: A kind passed as a category is named
- **WHEN** in file mode `add_observation` sends `category="correction"`, links that are not all
  source citations, and no kind
- **THEN** the remediation says to pass `kind="correction"`

#### Scenario: A vault kind is listed
- **WHEN** the vault overlay adds a kind
- **THEN** the remediation lists that kind too

### Requirement: Compact observations refuse other relations whole

In file mode, a compact `add_observation` that carries any relation outside that rule SHALL refuse as a whole with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`, SHALL name the admitted kinds, and SHALL write nothing. In file mode, an update of a rich unit that omits `kind` keeps its kind and SHALL refuse the same way, so it never moves the unit's relations to the page. An update that sends `keep_omitted` SHALL instead keep the unit's rich kind and commit the relations on the unit.

#### Scenario: A relation that is no source citation still needs a rich kind

- **WHEN** in file mode a compact observation carries a relation without the `sources` behaviour, such as a supersession, or one whose core relation does not bind the `sources` field, such as `evidenced_by`
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`, names the admitted kinds, and writes nothing

#### Scenario: A source link to a note that is no captured material still needs a rich kind

- **WHEN** in file mode a compact observation carries a `derived_from` link to an ordinary note
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND` and writes nothing

#### Scenario: A mixed call does not half-apply

- **WHEN** in file mode a compact observation carries one liftable and one non-liftable relation
- **THEN** the call refuses and neither the unit nor the page frontmatter changes

#### Scenario: A rich unit edited without its kind keeps its relations on the unit

- **WHEN** in file mode an agent updates a rich unit that carries a `derived_from` relation, sends the relation again and omits `kind`
- **THEN** the call refuses with `COMPACT_RELATIONS_REQUIRE_RICH_KIND` and the page is unchanged

#### Scenario: Ending one link of a rich unit does not need its kind again

- **WHEN** an agent edits a claim with `edit_note`, `until` and a new list of links, and omits `kind`
- **THEN** the claim keeps its kind, holds exactly the links that were sent, and carries its end
