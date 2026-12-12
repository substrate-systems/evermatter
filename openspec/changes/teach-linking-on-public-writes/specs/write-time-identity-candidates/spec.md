## MODIFIED Requirements

### Requirement: The write surface teaches linking
The `content` of `remember` and `replace_memory` and the listed `add_observation.text` and `create_note.content` descriptions SHALL carry one shared sentence that lists no entity types: wikilink each identity the text names, even with no page, and create the Entity of one the text is about as capture allows. The shipped capture texts SHALL permit an Entity for a stable identity central to the note or recurring, SHALL NOT require recurrence, and SHALL equal their packaged copies byte for byte.

#### Scenario: A client with only the tool schema is told
- **WHEN** a client reads the `remember` tool's schema and nothing else
- **THEN** the `content` description tells it to link the identities the note names

#### Scenario: A public-surface client is told on both write tools
- **WHEN** a client reads only the listed `add_observation` and `create_note` schemas
- **THEN** the `text` and `content` descriptions each carry the sentence

#### Scenario: The sentence lives once
- **WHEN** the shared sentence changes
- **THEN** the leaf and the public descriptions carry the new sentence with no other edit

#### Scenario: The capture texts allow a first-mention Entity
- **WHEN** a session wrote one note about an identity that has no Entity
- **THEN** the hook, the capture skill and the operations reference each permit resolving
  and creating it without a second mention, and none of the six shipped files still
  requires an identity to be recurring


## ADDED Requirements

### Requirement: An undeclared referent says when to act
The `undeclared_referents` block SHALL tell the client to resolve each name first. For a stable identity that is central to the text or recurring, the guidance SHALL tell the client to create the Entity when proactive capture is silent, and to offer the save and stop when it is advisory. The guidance SHALL tell the client to leave other names open. The response SHALL omit the block when proactive capture is off. The compact projection SHALL carry the guidance, so a hookless client receives it.

#### Scenario: An observation introduces a person with no page
- **WHEN** an agent calls `add_observation` on an existing page with text that newly wikilinks a person who has no page
- **THEN** the committed response carries the `undeclared_referents` block with the `create-entity` route and the guidance sentence

#### Scenario: An advisory capture setting asks before creating
- **WHEN** a write newly links an unpaged name and proactive capture is advisory
- **THEN** the compact receipt tells the client to offer the save and stop

#### Scenario: No block, no sentence
- **WHEN** a write newly links no name that lacks a page
- **THEN** the response carries neither the block nor the sentence

#### Scenario: A slashed link names a person only when its first folder is seen
- **WHEN** a write links `[[patterns/Kit Vale]]` and a folder whose name matches `patterns` by the vault's name key (case and Unicode form ignored) holds a page the writer may see
- **THEN** the referent is named `Kit Vale`, not `patterns/Kit Vale`
- **AND** when every page in that folder is withheld from the writer, the link reads as a title that holds a slash, and the response reveals nothing of the folder

#### Scenario: A link into a registered type folder names the person before the folder holds a page
- **WHEN** a write links `[[People/Kai Brandt]]` and the entity type registry declares `People` as a type folder
- **THEN** the referent is named `Kai Brandt`, whatever pages that folder holds
- **AND** the stored link keeps its written spelling, so it resolves once the Entity exists
