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

When the person shares a picture and the client can hand over its file, the agent SHALL keep the picture's exact bytes in that turn, as Evidence when it is proof and else as a Source, under `proactive_capture`. One that shows a password, a secret key, a payment card or a login code waits for the person's request. When a later session would need its meaning, the agent SHALL save that too. For a picture with nothing lasting, keeping the file is optional, and it SHALL get no other page and no note.

#### Scenario: A picture that is proof

- **WHEN** the person pastes a picture of a receipt, and the client can hand over the file
- **THEN** the agent keeps the picture's bytes as Evidence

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

- **WHEN** under `silent`, in a client that can send the file, the person pastes only a picture of a chat in which they promise a friend to bring something on a stated day
- **THEN** the agent keeps the picture's bytes, and saves the promise with its day and the friend, linked to the picture

### Requirement: The prompt hook asks for a pasted picture's bytes and meaning

Unless the level that it knows is `off` or `light`, the prompt hook of Claude Code and Codex SHALL add one text, in each of its modes, to a prompt that carries the client's mark for a pasted picture. The text SHALL ask for the exact bytes and for the meaning, as capture allows. The hook SHALL add it once for a prompt with several pictures, and also when the mark is the whole prompt. At `off` or `light`, without the mark, or where the prompt only quotes the mark, it SHALL NOT add it.

#### Scenario: The whole prompt is a picture

- **WHEN** the hook knows that the level is `balanced`, its mode is `mcp`, and the person sends a pasted picture and no words
- **THEN** the hook adds the picture text to that prompt

#### Scenario: The hook runs in its default mode

- **WHEN** neither the option `--activation-mode` nor `EVERMATTER_RETRIEVE_INJECT` sets a mode, so that the hook adds a reminder only, and the person sends a pasted picture twice in one session
- **THEN** the hook adds the picture text to both prompts, and the reminder to the first alone

#### Scenario: The level is not known

- **WHEN** the hook of a Cloud plugin holds no level that the account's server reported, or only one that is too old to count, no variable sets one, and the person sends a pasted picture
- **THEN** the hook adds the picture text, which asks only for what capture allows

#### Scenario: The person limits the hook

- **WHEN** the person switched the prompt hook off, or set a smallest prompt length for its mode `mcp` that a prompt with a picture does not reach
- **THEN** the hook does not add the picture text

#### Scenario: A prompt speaks of an image

- **WHEN** the person asks which image should go on a cover and pastes none
- **THEN** the hook does not add the picture text

#### Scenario: A prompt quotes the mark

- **WHEN** the client's mark stands only in a closed code block or code span, in a closed pasted text, in a quoted line or directly in quotation marks
- **THEN** the hook does not add the picture text

### Requirement: The answer to a sent picture names its meaning as the next step

The answer to a completed upload for a `save_source` or `save_evidence` call that saved a picture as a page SHALL hold a next step. The step SHALL ask for the picture's meaning on the pages of the people and work it concerns, unless it is saved already, as capture allows, and SHALL give the link to the kept picture, or name its page where the picture's name cannot stand in a link. An answer about another file, or one that names no page, SHALL hold no such step.

#### Scenario: The task was long

- **WHEN** an agent sends a pasted picture after several other calls
- **THEN** the answer asks for the meaning and gives the link to put into it

#### Scenario: A picture's name could speak as the step

- **WHEN** the kept picture's name holds a bracket, a bar, a heading or block mark, or a character that does not print
- **THEN** the step holds nothing of that name, and asks for a link to the page that the answer names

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

### Requirement: Only a save over the hook's own connection gets the finished send command

For the send command, a save SHALL mean a call of `save_source` or `save_evidence`. When a save over the hook's own connection succeeds and its reply holds one send for an existing file at an absolute path, the tool-result hook of Claude Code SHALL set up the skill's upload block and add its finished command, with the reply's values, unless a requirement that follows withholds it. The hook SHALL send nothing itself. For any other call it SHALL add no command.

#### Scenario: The block is not set up yet

- **WHEN** an agent saves a picture by its path over the hook's own connection, on a computer that never sent a file, and no requirement that follows withholds the command
- **THEN** the reply holds one command, and running it sends the picture

#### Scenario: Another server looks like Evermatter

- **WHEN** a tool of another server with a similar name answers with an upload address and a ticket, also with an address on this computer
- **THEN** the hook adds no command

### Requirement: The hook adds no command that it cannot make certain

The tool-result hook of Claude Code SHALL add no command when the reply is marked as an error or holds two different sends. It SHALL add none when the path of the save names no file, or one that the upload block can open as another file. It SHALL add none when the address or ticket is missing or holds a character that the reference does not allow. It SHALL add none when it cannot read the reference, when the block is not set up and cannot be written, or when it does not act at all.

#### Scenario: A ticket with a quote

- **WHEN** the reply's ticket holds a quote
- **THEN** the hook adds no command

#### Scenario: The reply names no single file to send

- **WHEN** the reply is marked as an error, or holds two different sends, or the path of the save is relative or names no file
- **THEN** the hook adds no command

#### Scenario: A Windows path without its drive

- **WHEN** on Windows the path of the save is not a full path with its drive
- **THEN** the hook adds no command, because the shell of the upload block can open another file there

#### Scenario: The reference is out of reach

- **WHEN** the skill's reference does not lie beside the hooks, or lacks the upload block or its command in the form that the hook fills in
- **THEN** the hook adds no command

#### Scenario: The block is not set up and cannot be written

- **WHEN** the copy of the upload block in the person's home folder is missing or differs from the reference's block, and the hook cannot write it
- **THEN** the hook adds no command
- **AND** it adds none when a copy is there and the hook cannot read it

#### Scenario: The block is set up in a folder that cannot be written

- **WHEN** the copy of the upload block is whole, the hook can read it, and it cannot write into the copy's folder
- **THEN** the hook adds the command, because it writes only a copy that is missing or differs

### Requirement: A variable stops the hook, and the engagement level does not

The tool-result hook of Claude Code SHALL not act at all, and so SHALL add no command, when `EVERMATTER_CAPTURE_NUDGE_DISABLE` holds a value. It SHALL not act either when it cannot tell where its data lies, or when it cannot read its input. The engagement level SHALL NOT withhold the command, also not at `off`.

#### Scenario: The variable is set

- **WHEN** `EVERMATTER_CAPTURE_NUDGE_DISABLE` holds a value that is not empty, `0` included, under this name or, where this name is not set, under a name that it had before
- **THEN** the hook does nothing, and so adds no command

#### Scenario: The engagement level is `off`

- **WHEN** the person's engagement level is `off` or `light`, the variable is not set, and the other requirements allow the command
- **THEN** the hook adds the command, because it adds the command before it looks at the level

#### Scenario: The hook cannot tell where its data lies

- **WHEN** the `EXOMEM_` name and the `EVERMATTER_` name of a setting for the place of the data hold different values that no option of the install settles, or the client gives no data folder to a plugin whose hook keeps its state there
- **THEN** the hook does nothing, and so adds no command

#### Scenario: The hook cannot read its input

- **WHEN** the input is empty, is no JSON object, or is larger than the hook reads
- **THEN** the hook does nothing, and so adds no command

### Requirement: An upload address on this computer needs no statement from the client

For a save over its own connection, the tool-result hook of Claude Code SHALL allow the command for an upload address on this computer, which is `localhost` or a loopback address, whatever the client states about the server. The reason is that such an address names no other computer. For an HTTPS address the upload block still follows a proxy that the person's own environment names. The requirement that follows SHALL apply only to an address on another computer.

#### Scenario: A server that the person did not set up names an address on this computer

- **WHEN** the hook can make the command certain, a save over the own connection answers with an upload address on this computer, and the client states `project` or `agent` as the source, or states nothing
- **THEN** the hook adds the command

#### Scenario: A host that only looks like this computer

- **WHEN** the name of the upload address's host only begins like `localhost` or like a loopback address
- **THEN** the address counts as one on another computer

### Requirement: Only the person's own configuration vouches for the upload host

For an upload address on another computer, the tool-result hook of Claude Code SHALL allow the command only over HTTPS and only on the host that the person's own configuration names for the called server. The `source` that the client states in the hook's input SHALL decide what is the person's own: `user`, `local`, and `plugin` under a name that the hook's own plugin gives a server. For every other source, and for an input without that statement, it SHALL add no command for such an address.

#### Scenario: The address is on another host

- **WHEN** a save over the own connection answers with an upload address on another computer, on a host other than the one that the person's own configuration names for the server
- **THEN** the hook adds no command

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

- **WHEN** the input holds no `mcp_server` object, or its `source` is no text or a value that the hook does not know
- **THEN** the hook adds no command for an address on another computer

#### Scenario: The person's entry for all projects

- **WHEN** the hook can make the command certain, over the own connection the client states `user`, both of the person's entries name hosts on other computers, and the upload address is an HTTPS address on the host of the entry for all projects under the server's registered name
- **THEN** the hook adds the command, and adds none for an address on the host of the private entry or for an address over plain HTTP

#### Scenario: The person's private entry, from a folder below

- **WHEN** the hook can make the command certain, over the own connection the client states `local`, both of the person's entries name hosts on other computers, the project's folder is below the folder of the private entry, and the upload address is an HTTPS address on the host of that entry
- **THEN** the hook adds the command, and adds none for an address on the host of the entry for all projects or for an address over plain HTTP

#### Scenario: Private entries for more than one folder

- **WHEN** the client states `local`, and the person has private entries under the server's registered name for more than one folder
- **THEN** the hook takes the entry of the project's folder or, failing that, of the nearest folder above it, and never the entry of a folder below or beside the project's

#### Scenario: Where the hook reads the person's entries

- **WHEN** the client states `user` or `local`
- **THEN** the hook reads the entry from the client's profile file `.claude.json`, in the folder that `CLAUDE_CONFIG_DIR` names or, without that variable, in the person's home folder, and from no other file
- **AND** for `local` it takes as the project's folder the one that `CLAUDE_PROJECT_DIR` names or, without that variable, the folder that it runs in

#### Scenario: The entry of the stated source is missing

- **WHEN** the client states `user` or `local`, the hook finds no entry there, and the upload address is on another computer, on the host that the person's other entry names
- **THEN** the hook adds no command

#### Scenario: An address that the hook cannot read

- **WHEN** the client states `user`, `local` or the plugin's own server, and the address there has no host, or has a variable in its host that the hook does not fill, or the hook cannot read the file that holds the address
- **THEN** the hook adds no command for an address on another computer, also when the installer's base URL names its host

#### Scenario: The stated place names no host on another computer

- **WHEN** over the own connection the client states `user`, `local` or the plugin's own server, and the entry or the definition there runs a program or names an address on this computer
- **THEN** for an address on another computer the hook adds the command only for an HTTPS address on the host of the base URL that the installer of the service wrote down, and never in an install that cannot read that base URL

#### Scenario: Where the hook reads the base URL

- **WHEN** the stated place names no host on another computer, and the install can read the base URL
- **THEN** the hook reads it from the settings file that `EVERMATTER_SERVICE_ENV` names or, without that variable, from the settings file that the installer of the service writes
- **AND** on Windows it reads it only from the file that the variable names, so without the variable it adds no command for an address on another computer

#### Scenario: The plugin's own server

- **WHEN** the hook can make the command certain, over the own connection the client states `plugin` and the name `plugin:<plugin>:<server>` that the manifest and the server definitions of the hook's own plugin give, and the upload address is an HTTPS address on another computer, on the host of that definition, with the plugin's address option in place of its placeholder
- **THEN** the hook adds the command, and adds none for an address on that host over plain HTTP

#### Scenario: A plugin of another name

- **WHEN** the client states `plugin` and a name with another plugin or another server in it, and the upload address is on another computer, on the host that the hook's own plugin names
- **THEN** the hook adds no command

#### Scenario: A build under another plugin name

- **WHEN** a self-hosted server serves its plugin under a name that it makes from its host, the build gives the hook the prefix of the tools under that name, a save goes through those tools, and the hook can make the command certain
- **THEN** the hook adds the command for an HTTPS address on the host of the server that the plugin carries, when the client states `plugin` and the server's name under that plugin
- **AND** for an address on another computer it adds none when the client states the server's name under another plugin

#### Scenario: The plugin's address option is empty

- **WHEN** the client states `plugin` and the name of the plugin's own server, and the address option that fills its definition is empty
- **THEN** the hook adds no command for an address on another computer, also when the installer's base URL names its host

#### Scenario: A plugin's server and a hook without a plugin

- **WHEN** the client states `plugin`, and no plugin manifest lies beside the hook, as with the installer's hook
- **THEN** the hook adds no command for an address on another computer, also when the installer's base URL names its host

#### Scenario: Another plugin takes the installed plugin's name

- **WHEN** a project settings file that the client honours enables another plugin under the name of the installed one, and that plugin keys its server as the installed one does
- **THEN** the client states the same `mcp_server` for that plugin's server, and the hook does not tell it apart from the installed plugin's, so that server gets the command that the installed plugin's server would get

#### Scenario: A linked worktree outside its main checkout

- **WHEN** the client states `local`, the project's folder is a linked Git worktree that is not below its main checkout, and the person's private entry is for the main checkout
- **THEN** the hook does not find that entry, because it looks only at the project's folder and each folder above it
- **AND** it adds no command for an address on another computer, unless one of those folders has a private entry under the server's registered name, which then stands for the private entry
