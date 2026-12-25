## ADDED Requirements

### Requirement: One command installs the self-hosted Antigravity plugin

`evermatter install-hook --client antigravity` SHALL install one plugin named `evermatter` with the local connection, the skills, the always-on rule and the hooks. It SHALL write no key into the plugin folder, and take no address from a file in the working directory. It SHALL refuse with the reason when it cannot give a working connection without one.

#### Scenario: The Cloud plugin is installed
- **WHEN** a person runs the command while the Evermatter Cloud plugin is installed
- **THEN** the self-hosted plugin replaces it, and each message gets the text of one plugin

#### Scenario: Antigravity is not installed
- **WHEN** the command finds no `agy`
- **THEN** it changes nothing and says what is missing

#### Scenario: The other client is connected to Evermatter Cloud
- **WHEN** the connection that the command finds is the address of Evermatter Cloud
- **THEN** it installs nothing and gives the line that installs the Cloud plugin

#### Scenario: A cloned folder names a server
- **WHEN** the command runs in a folder whose `.env` file names a server
- **THEN** the plugin is not connected to that server

#### Scenario: The vault is no folder
- **WHEN** the vault that is named, or that the command finds, is no folder
- **THEN** it installs nothing and names the path

### Requirement: Self-hosted Antigravity follows the saved level

While the plugin's own connection is this machine's service with a credentialed lane, its hooks SHALL ask it for the saved level at most once for each message of the person. Otherwise they SHALL ask nothing, and only the level that the plugin's own server told the agent SHALL count. While neither an answer in force nor the environment says a level, they SHALL state none and remind of nothing. Once Antigravity was started again, a level of one connection SHALL NOT count for another.

#### Scenario: Another client saved off
- **WHEN** a person saves `off` in another client and then sends a message
- **THEN** the hooks add only that level, and hold no turn from then on

#### Scenario: A conversation goes on after days
- **WHEN** the last answer is older than a day and the service does not answer
- **THEN** the hooks state no level and remind of nothing

#### Scenario: The plugin is connected to another server than this machine's
- **WHEN** `off` is saved at a server elsewhere, the service of this machine holds `balanced`, and the plugin of the server elsewhere is used
- **THEN** the hooks ask the service of this machine for nothing, and hold no turn

#### Scenario: There is no service to reach
- **WHEN** the client starts the plugin's server itself for a vault that no service of this machine serves
- **THEN** the hooks remind of nothing until that server told the agent the level, and then follow it

#### Scenario: The connection is changed by hand
- **WHEN** a person replaces the server in the plugin's connection file and starts Antigravity again
- **THEN** the level of the old server counts no more

### Requirement: A changed connection does not reach an open conversation

After a change of the plugin's connection, by hand, by a new install or by the other edition, its hooks SHALL ask nothing, add nothing and hold no turn in a conversation that they knew under another connection. They SHALL keep no level and no release that a server tells there. A new conversation SHALL follow the new connection once Antigravity was started again.

#### Scenario: The new connection is this machine's service
- **WHEN** a conversation began with a server elsewhere, a person connects the plugin to the service of this machine, and the conversation goes on
- **THEN** no text and no level of this machine's service enter that conversation, and the hooks do not ask that service

#### Scenario: The new connection is a server elsewhere
- **WHEN** a conversation began with the service of this machine, and the plugin is then connected to a server elsewhere or replaced by the Cloud edition
- **THEN** a level that is told in that conversation does not count for the new connection

#### Scenario: The first connection comes back
- **WHEN** the plugin is connected again to the server that the conversation began with
- **THEN** the hooks act in that conversation as before

### Requirement: Self-hosted Antigravity gets the start context

While the plugin's own connection is this machine's service with a credentialed lane, its hooks SHALL add the session context and the whole profile when a conversation starts. When neither came, they SHALL ask once more with the next message, and not again. With any other connection they SHALL add no memory of this machine. After the client shortened the conversation they SHALL add them again before the second model call that follows.

#### Scenario: A new conversation
- **WHEN** a person sends the first message of a conversation and the service answers
- **THEN** the session context and the whole profile are present before the first answer, or the text says what could not be read

#### Scenario: The service starts after the conversation
- **WHEN** the service does not answer at the first message, and answers at the second
- **THEN** the session context and the whole profile are present before the second answer

#### Scenario: A new conversation with another server than this machine's
- **WHEN** the plugin is connected to a server elsewhere, or to another vault, and a person sends the first message
- **THEN** no text from the memory of this machine's service is in the conversation
