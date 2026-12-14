## ADDED Requirements

### Requirement: A skills instruction for every client at every level
Evermatter SHALL ship one skills instruction in the user's voice, apart from the learning instruction. It SHALL say that the user's Evermatter keeps skills, and ask the agent to read and follow a skill listed in the conversation that fits the request, before writing anything the user will see, or to say it could not read it.

#### Scenario: A skill listed on an earlier turn is followed
- **WHEN** a recall listed a skill that writes messages in the user's name, and on a later turn the user asks for a text to a friend
- **THEN** the agent reads that skill before it drafts the text and the draft follows the skill

#### Scenario: A skill that cannot be read is reported
- **WHEN** the agent tries to read a listed skill that fits the request and the read fails
- **THEN** the agent tells the user before it writes the requested text

### Requirement: Setup places the skills instruction at every level
Setup SHALL place the skills instruction ahead of the learning instruction inside Evermatter's marked block, at every level. The three hosted-client guides SHALL show it ahead of the learning instruction, checked against the package text. A placed block SHALL keep the file's line endings.

#### Scenario: Light places only the skills instruction
- **WHEN** a user at the light level accepts the offered instruction
- **THEN** the instruction file holds the skills instruction and not the learning instruction

#### Scenario: A CRLF file stays CRLF
- **WHEN** setup places the two-paragraph text in a file that uses CRLF line endings
- **THEN** every line of the placed block ends with CRLF
