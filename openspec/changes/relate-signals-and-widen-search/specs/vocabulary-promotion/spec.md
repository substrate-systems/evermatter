## ADDED Requirements

### Requirement: Category ties live in their own registries

The registry `category-tie-kinds` SHALL declare the kinds of tie between categories, and its shipped pack SHALL hold `kind_of` and `related`.
The registry `category-ties` SHALL hold the ties: an empty shipped pack, and the vault overlay `_Schema/category-ties.yaml`.
Each tie SHALL name a `tie_kind`, a `from` category key and a `to` category key.
Both SHALL have inspect, save, history, restore and a promotion record.
Ties SHALL NOT be written into the semantic-language registry.

#### Scenario: The shipped list is empty

- **WHEN** a vault has no `_Schema/category-ties.yaml`
- **THEN** `schema.inspect` of `category-ties` lists no tie, and every search returns what it returned before this change

### Requirement: A tie save checks the tie's shape only

`tie_kind`, `from` and `to` SHALL be immutable, so a changed tie is another tie.
A save SHALL refuse a tie whose tie kind is not registered, or whose `from` and `to` are equal or are not well-formed category keys.
A tie endpoint that the category registry does not hold and no current unit carries SHALL produce a finding and SHALL NOT refuse the save.
A cycle of directed ties SHALL produce a finding and SHALL NOT refuse the save.

#### Scenario: A tie to an unknown word is a finding

- **WHEN** an agent saves `menu_direction` as a kind of `direction`, and no unit carries `menu_direction` yet
- **THEN** the save commits and its response carries a finding that names `menu_direction`

#### Scenario: A tie to itself is refused

- **WHEN** an agent saves a `related` tie from `goal` to `goal`
- **THEN** the save is refused naming `from` and `to`, and the overlay is unchanged

### Requirement: Tie kinds carry closed attributes that code implements

Each tie kind SHALL declare `direction`, one of `directed` and `symmetric`, `reach`, one of `transitive` and `one_step`, and a `label` that opens the reason of a hit it adds.
The shipped `kind_of` SHALL be `directed` and `transitive` with the label "a kind of", and `related` SHALL be `symmetric` and `one_step` with the label "related to".
Code SHALL branch only on the `direction` and `reach` values and SHALL NOT compare a tie kind's key.
A vault MAY add a tie kind with these attribute values.

#### Scenario: A vault tie kind follows its attributes

- **WHEN** a vault adds the tie kind `variant_of` with `direction: directed`, `reach: one_step` and the label "a variant of", and ties `rye_loaf` to `loaf` with it
- **THEN** a widened search for `loaf` adds `rye_loaf` with the reason "a variant of loaf", and does not add a variant of `rye_loaf`

### Requirement: A category tie re-reads no page and registers no category

A category tie SHALL be read from the in-memory registry snapshot at search time.
A tie save SHALL NOT change the semantic-language registry hash, any stored row or any page's parse state, and SHALL re-read no page.
A tie SHALL NOT register the categories it names: it SHALL NOT add them to the vault's category list or its usage counts, and the vocabulary handed to the Rust side SHALL NOT include either tie registry.

#### Scenario: A tie reaches old notes at once

- **WHEN** an agent ties `aim` as related to `goal` in a vault whose `aim` lines were saved a year ago
- **THEN** the next widened search for `goal` returns those lines, and no page is re-parsed

#### Scenario: A tie does not register its words

- **WHEN** the only mention of `menu_direction` in `_Schema/` is a tie
- **THEN** the category registry does not list `menu_direction`, and a page that uses it saves exactly as it would with no tie
