## ADDED Requirements

### Requirement: The shipped skill's description asks for recall before drafting as the user
The description of the shipped skill SHALL ask the agent to recall before it drafts text that the user will send as themselves, even one line, because the user's voice and the people involved live in memory. The agent decides what counts; no word list or detector SHALL decide it.

#### Scenario: A one-line message to a friend in a client that shows only skill descriptions
- **WHEN** a client shows the skill's description but not the server instructions, and the user asks the agent to text a friend a one-line reply in their name
- **THEN** the agent recalls before it drafts

#### Scenario: A template or fictional text that is not in the user's voice
- **WHEN** the user asks for a sample template or for a character's text in a story, which the user will not send as themselves
- **THEN** the agent drafts it without recall
