## ADDED Requirements

### Requirement: The public write tools teach linking and creation
The listed `add_observation.text` and `create_note.content` descriptions, and the `remember` and `replace_memory` `body` descriptions, SHALL carry one sentence read from one shared constant. The sentence SHALL tell the agent to wikilink each identity the text names even with no page yet, and, when the text is about an identity that has no page, to resolve it and create its Entity as the capture setting allows.

#### Scenario: A public-surface client is told on both write tools
- **WHEN** a client reads only the listed `add_observation` and `create_note` schemas
- **THEN** the `text` and `content` descriptions each carry the sentence

#### Scenario: The sentence lives once
- **WHEN** the shared sentence changes
- **THEN** the leaf and the public descriptions carry the new sentence with no other edit

### Requirement: An undeclared referent says when to act
The `undeclared_referents` block SHALL carry one fixed guidance sentence: resolve each name before creating, create the Entity when the identity is stable and central to the text or recurring, and otherwise dismiss the name. The compact projection SHALL carry the sentence, so that a hookless client receives it.

#### Scenario: An observation introduces a person with no page
- **WHEN** an agent calls `add_observation` on an existing page with text that newly wikilinks a person who has no page
- **THEN** the committed response carries the `undeclared_referents` block with the `create-entity` route and the guidance sentence

#### Scenario: No block, no sentence
- **WHEN** a write newly links no name that lacks a page
- **THEN** the response carries neither the block nor the sentence
