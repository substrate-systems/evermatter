## ADDED Requirements

### Requirement: Agents are told to recall with the question before asking the person to choose
The balanced recall contract and the `recall_context` tool description SHALL each carry the sentence "Before you ask the person to choose, recall with the question as the turn and apply a standing decision that settles it." The sentence SHALL be absent from the `light` and `off` recall contracts.

#### Scenario: Balanced carries the sentence
- **WHEN** a client reads the balanced recall contract or the `recall_context` description
- **THEN** both hold the sentence

#### Scenario: Light and off omit it
- **WHEN** a client reads the `light` or `off` recall contract
- **THEN** the sentence is absent
