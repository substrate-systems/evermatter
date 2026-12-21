## ADDED Requirements

### Requirement: Agents are told to consult standing decisions at each decision point
The `recall_context` tool description SHALL tell the agent to recall with the decision as the turn before it asks the person to choose, presents a plan, changes phase or stops; to apply and cite a standing decision that settles a routine choice; to say so before acting against one; and to always ask about money, production, irreversible or public steps. The agent SHALL judge which case applies; no word list SHALL decide it. The bootstrap recall contracts SHALL NOT carry the sentence.

#### Scenario: The recall tool description carries the sentence
- **WHEN** a client lists the tools
- **THEN** the `recall_context` description holds the sentence

#### Scenario: A reserved class still goes to the person
- **WHEN** a standing decision seems to settle a step that spends money, changes production, cannot be undone or makes something public
- **THEN** the sentence tells the agent to ask the person about it
