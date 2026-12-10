## MODIFIED Requirements

### Requirement: The write surface teaches linking
The `remember` and `replace_memory` `content` descriptions and the listed `add_observation.text` and `create_note.content` descriptions SHALL carry one shared sentence that lists no entity types: wikilink each identity the text names, even with no page, and create the Entity of one the text is about, as capture allows. The shipped capture texts SHALL permit an Entity for a stable identity central to the note or recurring, SHALL NOT require recurrence, and SHALL stay byte-identical with their packaged copies.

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
The `undeclared_referents` block SHALL carry one fixed guidance sentence: resolve each name before creating, create the Entity when the identity is stable and central to the text or recurring, and otherwise leave the name open. It SHALL NOT tell the agent to dismiss a name, because a dismissal mutes that name on every page. The compact projection SHALL carry the sentence, so that a hookless client receives it.

#### Scenario: An observation introduces a person with no page
- **WHEN** an agent calls `add_observation` on an existing page with text that newly wikilinks a person who has no page
- **THEN** the committed response carries the `undeclared_referents` block with the `create-entity` route and the guidance sentence

#### Scenario: No block, no sentence
- **WHEN** a write newly links no name that lacks a page
- **THEN** the response carries neither the block nor the sentence
