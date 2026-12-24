## ADDED Requirements

### Requirement: One command installs the self-hosted Antigravity plugin

`evermatter install-hook --client antigravity` SHALL install one plugin named `evermatter` with the local connection, the skills, the always-on rule and the hooks. It SHALL write no key into the plugin folder. It SHALL refuse with the reason when it cannot give a working connection without one.

#### Scenario: The Cloud plugin is installed
- **WHEN** a person runs the command while the Evermatter Cloud plugin is installed
- **THEN** the self-hosted plugin replaces it, and each message gets the text of one plugin

#### Scenario: Antigravity is not installed
- **WHEN** the command finds no `agy`
- **THEN** it changes nothing and says what is missing

### Requirement: Self-hosted Antigravity gets the start context

The hooks of the self-hosted plugin SHALL add the session context and the whole profile when a conversation starts. After the client shortened the conversation they SHALL add them again before the second model call that follows.

#### Scenario: A new conversation
- **WHEN** a person sends the first message of a conversation
- **THEN** the session context and the whole profile are present before the first answer, or the text says what could not be read
