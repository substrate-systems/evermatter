## MODIFIED Requirements

### Requirement: The engagement guidance teaches reason codes and family dispositions

The bootstrap engagement guidance SHALL teach that a dismissal carries a reason code as the leading token of its why, and name the closed vocabulary. A user's request to stop hearing about a kind of signal SHALL be answered by quieting that family, never by lowering prominence: over MCP through `memory_settings` notices, elsewhere through triage with a reason. The guidance SHALL state that a quiet family is silent on the carriers but still reviewable on request.

#### Scenario: The bootstrap payload names the vocabulary and the family route

- **WHEN** bootstrap is requested at the compact detail
- **THEN** the engagement guidance lists the reason codes
- **AND** names the route for the surface: `memory_settings` notices on MCP, otherwise the family review reference form and the three disposition actions
- **AND** the payload size remains under the compact ceiling

#### Scenario: A missing family is not a clean family

- **WHEN** the guidance describes a due-state block that omits a family
- **THEN** it says the omission is not evidence that the family is clean
