## ADDED Requirements

### Requirement: The server instructions ask for a fitting skill on every turn

The server instructions SHALL ask the agent, within their first 512 characters, to read and follow a listed skill that fits a turn before it answers, on any turn. The catalogue SHALL still be sent once per conversation. Delivery SHALL grant no authority: the agent decides whether a skill fits.

#### Scenario: A later turn in a client that loads no skills of its own

- **WHEN** a tool-only client received the catalogue on an earlier turn, and a later turn asks for a message in the user's name that a listed skill covers
- **THEN** the server instructions that the client read at connection ask it to read and follow that skill before it answers
- **AND** the recall response for that turn does not list the catalogue again

#### Scenario: The rule survives a client that reads only the start of the instructions

- **WHEN** a client keeps only the first 512 characters of the server instructions
- **THEN** the sentence that asks for a fitting skill is inside them

### Requirement: The skills listing survives a slow turn

The skills listing SHALL compile before every activation stage that reads the turn, and only an overflowing listing SHALL read the turn, for its `turn_items`, after those stages. A request that cannot afford its stage reserve SHALL report the skills as `unavailable`, not absent.

#### Scenario: The turn stages run out of time

- **WHEN** a recall's request deadline passes while its turn slice or task context is being built
- **THEN** the response still lists the visible skills, with state `ready` or `unchanged`

#### Scenario: An overflowing listing on a request out of time

- **WHEN** the visible skills overflow `skills_max_chars` and the request cannot afford the turn-items stage
- **THEN** the response serves the listing and its names, and no `turn_items`

### Requirement: The server instructions ask for a recall before writing in the user's name

The server instructions SHALL ask the agent to recall before it writes anything in the user's name, as well as before it answers about the user's life or work. A client that lists no skills of its own learns of a fitting skill only from a recall, so a drafting request that skips recall skips the skill.

#### Scenario: A first-turn drafting request in a client without hooks or a skill list

- **WHEN** the first turn of a conversation asks for a message in the user's name, in a client that reads the server instructions and lists no skills of its own
- **THEN** the server instructions ask the agent to call `recall_context` before it writes the message
- **AND** a skill that the recall lists and that fits the request is read and followed before the draft

#### Scenario: Writing in a character's voice is not writing in the user's name

- **WHEN** the user asks for text in the voice of a fictional character, with nothing of their own life in the request
- **THEN** the rule to recall before writing in the user's name does not apply to it
