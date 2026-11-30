## ADDED Requirements

### Requirement: Relations Declare Their Cue Nouns
A relation entry MAY declare `cue_nouns`, a list of nouns that name the relation from one person's side, such as `wife` for `spouse_of`. A vault overlay MAY add cue nouns to a core relation, including nouns in other languages. Cue detection SHALL take these nouns from the registry, and code SHALL hold no list of relationship words.

#### Scenario: A vault adds a cue noun in another language
- **WHEN** a vault overlay adds a cue noun to `friend_of`
- **THEN** cue detection recognises that noun as a cue for `friend_of`

### Requirement: Core Kin Relations
The core pack SHALL declare `parent_of` and `child_of` as directed inverses and `sibling_of` as symmetric, each in the `kinship` family with person endpoints. `kin_of` SHALL remain for other relatives.

#### Scenario: A parent relation reads from both ends
- **WHEN** a page records `child_of` to another person page
- **THEN** the graph shows the inverse `parent_of` from the other page
