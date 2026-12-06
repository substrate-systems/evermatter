## ADDED Requirements

### Requirement: A Collection Can Declare Speech Hints

A collection manifest SHALL accept `speech_hints`, with `term` naming a string field of the item schema and an optional `match` that takes the `claims.match` predicate keys and is parsed and evaluated by the same code. Code SHALL find speech vocabularies by this declaration only, never by a collection's title. `add_record`'s `new_collection` SHALL accept a `speech_hints` declaration.

#### Scenario: The first term creates the vocabulary

- **WHEN** an agent calls `add_record` with the row `{term: "Kestrel Labs"}` and a `new_collection` that declares `speech_hints: {term: term}`
- **THEN** the collection is created and declared
- **AND** the next speech job claimed for any recording takes "Kestrel Labs" as a candidate

#### Scenario: A renamed vocabulary

- **WHEN** the person renames a speech vocabulary collection
- **THEN** its terms still apply

### Requirement: Speech Vocabularies Are Visible And Validated

The collection inventory SHALL show a collection's `speech_hints` declaration and `match`. Every Records write path to a declared vocabulary (add, edit and bulk rows) SHALL refuse a row whose term fails the speech term validator.

#### Scenario: An agent looks for a vocabulary

- **WHEN** an agent lists the Records collections
- **THEN** each speech vocabulary shows its declaration and `match`

#### Scenario: An invalid term row

- **WHEN** an agent adds a row whose term holds a line break to a declared vocabulary
- **THEN** the row is refused with a reason that names the term rule
