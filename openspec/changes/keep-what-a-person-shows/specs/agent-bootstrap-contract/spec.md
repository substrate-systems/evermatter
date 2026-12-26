## ADDED Requirements

### Requirement: What the person shows counts as said

The capture predicate for what the person says about themselves SHALL cover what they show, also when it stands only in a picture. How to reach a person they know SHALL count as lasting, also when the task uses it once, and SHALL go on that person's Entity when one resolves uniquely, otherwise in one short compiled observation. A stranger's name or username SHALL NOT be saved as a contact.

#### Scenario: A username that stands only in a picture is saved

- **WHEN** under `silent` the person shows a chat in which a friend with a page of their own gives a username, and asks for a command that uses it
- **THEN** the agent answers and saves the username on the friend's page in that turn, without being asked

#### Scenario: A known person has no page yet

- **WHEN** under `silent` the person shows a chat in which a friend without a page gives a username
- **THEN** the agent saves the username in one short compiled observation that names the friend

#### Scenario: Strangers in a picture get no page

- **WHEN** the person shows a public thread and asks what it advises
- **THEN** the agent saves none of the writers' usernames as a contact

### Requirement: A picture the person shares is kept with its meaning

When the person shares a picture and the client can hand over its file, the agent SHALL keep the picture's exact bytes as a Source in that turn, under `proactive_capture`, unless it shows a secret. When a later session would need what the picture means, the agent SHALL save that meaning too, as the next requirement states. For a picture with nothing lasting, keeping the file is optional, and the picture SHALL get no note and no page other than the Source page of a kept file.

#### Scenario: A joke picture gets no note

- **WHEN** the person pastes a joke picture
- **THEN** the agent writes no note, page, fact or plan from it
- **AND** its file may be kept, with the Source page that a kept file has

### Requirement: A picture that cannot be sent still has its meaning saved

When the client gives the agent no file for a picture, or cannot run the send, the agent SHALL save what the picture means, as capture allows, and tell the person that the picture itself was not kept. The answer to a save that waits for a picture's file SHALL name that step after the send step. The answer to a save that waits for another kind of file SHALL NOT hold it.

#### Scenario: The client cannot hand over the file

- **WHEN** the client shows the agent a picture but gives no file
- **THEN** the agent saves what the picture means and says that the picture itself was not kept

#### Scenario: The client has the file but cannot run the send

- **WHEN** an agent in a client without a shell or the skill saves a picture by its path
- **THEN** the answer names the send, and after it the step to save what the picture means and to tell the person that the picture itself was not kept

#### Scenario: Another kind of file waits for its bytes

- **WHEN** an agent saves a file that is no picture by its path
- **THEN** the answer holds the send step and no step about a picture

### Requirement: A picture's meaning names people, reason and outcome

What a picture means SHALL be saved as who is in it, when, why the person showed it, what was decided or promised and what followed, as far as each is known. It SHALL link to the kept picture and to the people and the work it concerns. Text read out of the picture alone SHALL NOT count as its meaning.

#### Scenario: A chat is pasted without a word

- **WHEN** under `silent` the person pastes only a picture of a chat in which they promise a friend to bring something on a stated day
- **THEN** the agent keeps the picture's bytes, and saves the promise with its day and the friend, linked to the picture

### Requirement: The prompt hook asks for a pasted picture's bytes and meaning

At `balanced` and `maximal`, the prompt hook SHALL add one text to a prompt that carries the client's mark for a pasted picture. The text SHALL ask for the exact bytes and for the meaning. The hook SHALL add it once for a prompt with several pictures, and also when the mark is the whole prompt. A prompt without the mark, and any prompt at `light` or `off`, SHALL NOT carry it.

#### Scenario: The whole prompt is a picture

- **WHEN** at `balanced` the person sends a pasted picture and no words
- **THEN** the hook adds the picture text to that prompt

#### Scenario: A prompt speaks of an image

- **WHEN** the person asks which image should go on a cover and pastes none
- **THEN** the hook does not add the picture text

### Requirement: The answer to a sent picture names its meaning as the next step

The answer to a completed upload that saved a picture as a page SHALL hold a next step. The step SHALL ask for the picture's meaning on the pages of the people and work it concerns, unless it is saved already, as capture allows, and SHALL give the link to the kept picture. An answer about another file, or one that names no page, SHALL hold no such step.

#### Scenario: The task was long

- **WHEN** an agent sends a pasted picture after several other calls
- **THEN** the answer asks for the meaning and gives the link to put into it

### Requirement: The hook's own connection is the server whose tools its install names

In these requirements, the own connection of the tool-result hook SHALL mean the server whose tools the hook's install names, and nothing else. Where a build gives the hook the prefix of the tools of its plugin's server, the whole tool name SHALL match. A hook without a prefix SHALL take a server registered as `evermatter` or `exomem`, alone or in a plugin of either name. The plugin without a server SHALL also take a connector of the person's account under that name.

#### Scenario: A build gives the hook the prefix of its server's tools

- **WHEN** a build gives the hook the prefix of the tools of its plugin's server, as the builds of the Cloud plugin and of the plugin that a self-hosted server serves under its host's name do
- **THEN** a save through that server's tools is over the own connection, and a save through a server that the person added as `evermatter` is not

#### Scenario: A plugin whose hook has no prefix

- **WHEN** a plugin named `evermatter`, or `exomem` as the product was named before, carries a server keyed `evermatter`, and its hook has no prefix
- **THEN** a save through that server's tools is over the own connection, and so is a save through a server that the person added under either name

#### Scenario: A copy of a plugin, renamed by hand

- **WHEN** a person gives a copy of a plugin a name that is neither `evermatter` nor `exomem`, and changes nothing else
- **THEN** the client names the tools of the copy's server after the new name, while the hook has the old prefix or none, so a save through them is not over the own connection and gets no command

### Requirement: Claude Code gets the finished send command

When a save over the hook's own connection waits for an existing file at an absolute path, the tool-result hook of Claude Code SHALL set up the skill's upload block and add its finished command, with the reply's values. The hook SHALL send nothing itself. It SHALL add nothing when the two requirements that follow allow no command for the upload address, when the reference is absent, or when the address or ticket holds a character that the reference does not allow.

#### Scenario: The block is not set up yet

- **WHEN** an agent saves a picture by its path on a computer that never sent a file
- **THEN** the reply holds one command, and running it sends the picture

#### Scenario: A ticket with a quote

- **WHEN** the reply's ticket holds a quote
- **THEN** the hook adds no command

#### Scenario: Another server looks like Evermatter

- **WHEN** a tool of another server with a similar name answers with an upload address and a ticket
- **THEN** the hook adds no command

#### Scenario: The address is on another host

- **WHEN** a save over the own connection answers with an upload address on another computer, on a host other than the one that the person's own configuration names for the server
- **THEN** the hook adds no command

### Requirement: An upload address on this computer gets the command from every source

For a save over its own connection, the tool-result hook of Claude Code SHALL add the command for an upload address on this computer, which is `localhost` or a loopback address, whatever the client states about the server. The reason is that such a send carries the file to no other computer. The requirement that follows SHALL apply only to an address on another computer.

#### Scenario: A server that the person did not set up names an address on this computer

- **WHEN** the client states `project` or `agent` as the source, or states nothing, and the upload address is on this computer
- **THEN** the hook adds the command

### Requirement: Only the person's own configuration vouches for the upload host

For an upload address on another computer, the tool-result hook of Claude Code SHALL take the host only from configuration that the person owns. The `source` that the client states for the called server in the hook's input SHALL decide whether the person owns it: `user` and `local` are the person's own, and so is `plugin` under a name that the hook's own plugin gives a server. For every other source, and for an input without that statement, the hook SHALL add no command for such an address.

#### Scenario: A shared file defines the server

- **WHEN** the client states `project` as the source, and the upload address is on another computer, on the host that the person's own entries name
- **THEN** the hook adds no command

#### Scenario: An agent file brings its own server

- **WHEN** the client states `agent` as the source, and the upload address is on another computer, on the host that the person's private entry for the project names
- **THEN** the hook adds no command

#### Scenario: A connector of the person's account

- **WHEN** the client states `claudeai` as the source, also when that connector is the own connection of the hook's install
- **THEN** the hook adds no command for an address on another computer, because the client stores no address for a connector and the hook takes none from elsewhere

#### Scenario: The client does not say where the server comes from

- **WHEN** the input holds no `mcp_server`, or its `source` is no text or a value that the hook does not know
- **THEN** the hook adds no command for an address on another computer

#### Scenario: The person's entry for all projects

- **WHEN** the client states `user`, both of the person's entries name hosts on other computers, and the upload address is on the host of the entry for all projects under the server's registered name
- **THEN** the hook adds the command, and adds none for an address on the host of the private entry

#### Scenario: The person's private entry, from a folder below

- **WHEN** the client states `local`, both of the person's entries name hosts on other computers, the project's folder is below the folder of the private entry, and the upload address is on the host of that entry
- **THEN** the hook adds the command, and adds none for an address on the host of the entry for all projects

#### Scenario: The entry of the stated source is missing

- **WHEN** the client states `user` or `local`, the hook finds no entry there, and the upload address is on another computer, on the host that the person's other entry names
- **THEN** the hook adds no command

#### Scenario: The entry has no address of its own

- **WHEN** the client states `user` or `local`, and the entry runs a program or names an address on this computer
- **THEN** the hook adds the command for an address on another computer only on the host of the base URL that the installer of the service wrote down, and never in an install that cannot read that base URL

#### Scenario: The plugin's own server

- **WHEN** the client states `plugin` and the name `plugin:<plugin>:<server>` that the manifest and the server definitions of the hook's own plugin give, and the upload address is on another computer, on the host of that definition, with the plugin's address option in place of its placeholder
- **THEN** the hook adds the command

#### Scenario: A plugin of another name

- **WHEN** the client states `plugin` and a name with another plugin or another server in it, and the upload address is on another computer, on the host that the hook's own plugin names
- **THEN** the hook adds no command

#### Scenario: A build under another plugin name

- **WHEN** a self-hosted server serves its plugin under a name that it makes from its host, the build gives the hook the prefix of the tools under that name, and the client states `plugin` and the server's name under that plugin
- **THEN** the hook adds the command for an address on the host of the server that the plugin carries, and adds none when the client states the server's name under another plugin

#### Scenario: The plugin's address option is empty

- **WHEN** the client states `plugin` and the name of the plugin's own server, and the address option that fills its definition is empty
- **THEN** the hook adds no command for an address on another computer, also when the installer's base URL names its host

#### Scenario: A plugin's server and a hook without a plugin

- **WHEN** the client states `plugin`, and no plugin manifest lies beside the hook, as with the installer's hook
- **THEN** the hook adds no command for an address on another computer, also when the installer's base URL names its host

#### Scenario: Another plugin takes the installed plugin's name

- **WHEN** a project settings file that the client honours enables another plugin under the name of the installed one
- **THEN** the client states the same `mcp_server` for that plugin's server, and the hook does not tell it apart from the installed plugin's

#### Scenario: A linked worktree outside its main checkout

- **WHEN** the client states `local` in a linked Git worktree that is not below its main checkout
- **THEN** the hook finds no private entry and adds no command for an address on another computer
