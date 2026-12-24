## ADDED Requirements

### Requirement: One command installs the self-hosted Antigravity plugin

`evermatter install-hook --client antigravity` SHALL install one plugin named `evermatter` with the local connection, the skills, the always-on rule and the hooks. It SHALL write no key into the plugin folder. It SHALL refuse with the reason when it cannot give a working connection without one.

#### Scenario: The Cloud plugin is installed
- **WHEN** a person runs the command while the Evermatter Cloud plugin is installed
- **THEN** the self-hosted plugin replaces it, and each message gets the text of one plugin

#### Scenario: Antigravity is not installed
- **WHEN** the command finds no `agy`
- **THEN** it changes nothing and says what is missing

#### Scenario: The other client is connected to Evermatter Cloud
- **WHEN** the connection that the command finds is the address of Evermatter Cloud
- **THEN** it installs nothing and gives the line that installs the Cloud plugin

#### Scenario: The vault is no folder
- **WHEN** the vault that is named, or that the command finds, is no folder
- **THEN** it installs nothing and names the path

### Requirement: Self-hosted Antigravity follows the saved level

The hooks of the self-hosted plugin SHALL ask the service for the saved level at most once for each message of the person. They SHALL state a level only while an answer in force, or the environment, says it.

#### Scenario: Another client saved off
- **WHEN** a person saves `off` in another client and then sends a message
- **THEN** the hooks add only that level, and hold no turn from then on

#### Scenario: A conversation goes on after days
- **WHEN** the last answer is older than a day and the service does not answer
- **THEN** the hooks state no level

### Requirement: Self-hosted Antigravity gets the start context

The hooks of the self-hosted plugin SHALL add the session context and the whole profile when a conversation starts. After the client shortened the conversation they SHALL add them again before the second model call that follows.

#### Scenario: A new conversation
- **WHEN** a person sends the first message of a conversation
- **THEN** the session context and the whole profile are present before the first answer, or the text says what could not be read
