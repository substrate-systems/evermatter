## ADDED Requirements

### Requirement: An Evermatter tool result stores the level for the hooks

A `PostToolUse` hook SHALL store the coding level as the `hook_cadence` record, with a one-day expiry. It SHALL take the level from the `engagement` of a structured `read_instructions` result, in whatever context the server placed the connection, or from a `memory_settings` change. A saved level SHALL count in every install. A default, configuration or environment level of the server SHALL count only in an edition of a remote account.

#### Scenario: A Cloud hook runs at the saved level
- **WHEN** a Cloud hook has no REST lane, the person's saved level is `maximal`, and the agent's `read_instructions` result names `maximal` from a saved preference
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: A call from Codex code mode still counts
- **WHEN** the agent calls `read_instructions` from a Codex code-mode cell
- **THEN** the `PostToolUse` hook stores the saved level from the call's result

#### Scenario: A level that nobody saved reaches an edition of a remote account
- **WHEN** the hook of such an edition reads a `read_instructions` result whose `engagement` source is `default`, `config` or `env`
- **THEN** it stores that level for a day, and the next prompt and Stop act at it

#### Scenario: A level that nobody saved teaches a local install nothing
- **WHEN** the hook of an install for a local vault reads the source `default`, `config` or `env`
- **THEN** it leaves the stored record unchanged

#### Scenario: A reply that proves no level
- **WHEN** the call failed or was refused, or the server could not read the saved preference and its environment sets no level
- **THEN** the hook of every install leaves the stored record unchanged

#### Scenario: An unreadable preference behind a configuration level
- **WHEN** the stored level is `off`, and a `read_instructions` result names the source `config` and an unavailable preference
- **THEN** `off` stays in force, and the next Stop asks for nothing

#### Scenario: A connection in the conversation context
- **WHEN** the result's `engagement` has the context `conversation`, and its `preference` names `light` as the saved coding level with no operator override
- **THEN** the hook stores `light`, not the conversation's level

#### Scenario: A conversation connection with no saved level
- **WHEN** an edition of a remote account reads a result with the context `conversation`, the source `default` and no saved level
- **THEN** the hook stores the coding default, not the conversation's default

#### Scenario: Only a conversation level is saved
- **WHEN** the result has the context `conversation`, and the person saved a level for conversations and none for coding
- **THEN** the hook leaves the stored record unchanged, because the reply does not show the level for coding

#### Scenario: The level changes during a conversation
- **WHEN** the agent sets involvement to `off` through `memory_settings` and the reply shows `off` in force for coding
- **THEN** the hooks resolve `off` from then on

#### Scenario: A settings call that changes no coding level
- **WHEN** a `memory_settings` call only shows the settings, changes the conversation level, resets a level or is refused
- **THEN** the hook leaves the stored record unchanged

#### Scenario: A Grok Build result
- **WHEN** Grok Build passes the result as its MCP output type with the text of a successful reply
- **THEN** the hook reads the level from that text, and an error variant, a cut payload or another output type stores nothing

#### Scenario: A client cuts a long reply
- **WHEN** Antigravity or Grok Build cuts a `read_instructions` reply before the level and names the file with the whole reply in the conversation's own folder
- **THEN** the hook reads the level from that file

#### Scenario: A cut reply names a file elsewhere
- **WHEN** the named file is missing, or lies outside the conversation's own folder, also through a link
- **THEN** the hook does not read it, and the stored record stays unchanged when the cut text shows no level

### Requirement: Only the install's own connection teaches the level

The hooks SHALL store a level only in MCP activation mode and only from the install's own Evermatter connection: the plugin's own server where a Claude, Antigravity or Grok edition carries one, else the connection named exactly Evermatter or Exomem. A save on any Evermatter connection whose results reach the hook SHALL count as a save.

#### Scenario: A second connection has another level
- **WHEN** the stored level is `off`, and a `read_instructions` result from another Evermatter connection, such as one named `evermatter-work`, names `balanced`
- **THEN** `off` stays in force, and a successful save on that connection still counts as a save

#### Scenario: A plugin follows its own server
- **WHEN** an edition that carries its server also gets results from another server, such as a claude.ai connector named Evermatter or a server named `evermatter_work` or `work-evermatter`
- **THEN** only the results of the plugin's server store a level

#### Scenario: An install outside MCP activation mode
- **WHEN** a local install without that mode reads a result that names a saved level
- **THEN** the hook stores no level

### Requirement: A hook of a remote account never guesses the level

With an unknown level, a hook in an edition of a remote account SHALL NOT act at `balanced` or at the level in the configuration of the machine that it runs on. The prompt hook SHALL serve the level-neutral activation text, and the Stop hook SHALL ask for no save. The packaged self-hosted archive SHALL resolve the level as an install for a local vault does.

#### Scenario: A day passes after the person saved off
- **WHEN** a person saved `off`, the stored level is older than a day, and a turn lands work in Codex
- **THEN** the prompt hook serves the level-neutral text, and the Stop hook asks for nothing

#### Scenario: No level was ever read
- **WHEN** a Cloud edition runs its first turn on a machine whose configuration file says `maximal`
- **THEN** the prompt hook serves the level-neutral text, and the Stop hook asks for nothing

#### Scenario: A conversation longer than a day
- **WHEN** the stored level becomes older than a day during a conversation, and no later Evermatter result in it shows the level
- **THEN** the hooks serve the level-neutral text and ask for nothing until a result shows the level again

#### Scenario: A local install
- **WHEN** hooks from `install-hook` hold no stored level and the configuration file says `light`
- **THEN** they act at `light`

### Requirement: Only a structured Evermatter tool result supplies the level

Of all that a conversation contains, a hook SHALL take a level only from the structured result of an Evermatter tool, never from transcript, user or assistant text.

#### Scenario: Text that imitates the block is ignored
- **WHEN** a user message, a page the agent quoted or a script's printed output contains an `engagement` block naming `maximal`
- **THEN** the hook stores no level from it

### Requirement: An Evermatter tool result records the agent's writes for the Stop hook

The `PostToolUse` hook SHALL record each successful Evermatter write and episode record in the session state that the Stop hook reads, so the capture reminder and the episode ask treat a write made from any calling mode as a write.

#### Scenario: A code-mode save quiets the capture reminder
- **WHEN** the agent saves a note from a Codex code-mode cell in a turn
- **THEN** the Stop hook of that turn does not ask for a capture check

#### Scenario: A refused or failed save is not a write
- **WHEN** the result of an Evermatter write is an error, or a successful call whose text is a refusal
- **THEN** the hook records no write

### Requirement: The hooks that keep the level check who can write to its folder

On Linux and macOS, the prompt, Stop and tool-result hooks SHALL keep the level, save marks and reminder timing only in a state folder that the person owns. Neither it nor a folder above it SHALL give write access to everyone or to a group, except to the person's private group on Linux and for a sticky folder above. The installer SHALL apply the same check to its hook and configuration folders. The compaction checkpoint hook is outside this check and reads only its own state folder's mode.

#### Scenario: Folders that a client created for the person's private group
- **WHEN** on Linux the person owns the plugin's data folder and the folders above it that have group write, none of them has an access list, and their group is the person's primary group, bears the person's account name and has no other member
- **THEN** the tool-result hook stores the level there, in a state folder that it creates with mode 0700

#### Scenario: A folder that others can write to
- **WHEN** such a folder gives write access to everyone, or to a group that has another name or another member
- **THEN** the hook stores no level and reports no error to the client
- **AND** a hook of a remote account knows no level, unless `EVERMATTER_PROMINENCE` sets one

#### Scenario: A state folder of another account, or a symlink on the path
- **WHEN** another account owns the state folder, or a part of its path is a symlink
- **THEN** the hook stores no level and reports no error to the client

#### Scenario: A sticky folder above the state folder
- **WHEN** a folder above the state folder, such as `/tmp`, gives write access to everyone and has the sticky bit
- **THEN** the check accepts it only if root or the person owns it

## MODIFIED Requirements

### Requirement: Hook-capable clients are told what their hooks read

Where the detected client resolves to the coding context, bootstrap and every arm of the agent-accessible operation SHALL serve a hook-cadence statement; no other surface SHALL. For a local install it SHALL name the operator environment, then the saved level, which only hooks in MCP activation mode receive, then the client machine's configuration file. For a plugin of a remote account it SHALL name the last `read_instructions` reply as the source and `memory_settings` to change the level.

#### Scenario: Hooks that cannot receive the saved level are named
- **WHEN** a client in the coding context inspects its settings
- **THEN** the hook-cadence statement says that only hooks installed in MCP activation mode receive the saved level

#### Scenario: A plugin of a remote account is not sent to the local command
- **WHEN** a client in the coding context reads its instructions
- **THEN** the statement limits the machine's configuration file and `evermatter prominence` to a local install, and names `memory_settings` for a plugin of a remote account

### Requirement: Client hooks resolve their level from the stored saved level

In an install for a local vault, each hook SHALL resolve its level from the operator environment, then the stored level, then the machine configuration file, then its default. In an edition of a remote account, each hook SHALL resolve it from the operator environment, then the stored level, and else as unknown. A failed fetch SHALL NOT clear the stored level; a `none` block or a day without renewal SHALL end it. The Stop hook SHALL make no network call to resolve its level.

#### Scenario: A saved level reaches the hooks
- **WHEN** a person's saved level is `maximal`, the operator environment and the machine configuration set no level, and the prompt hook's session fetch returns a packet
- **THEN** the next Stop of that session resolves `maximal`

#### Scenario: The operator environment still wins
- **WHEN** the operator environment sets `light` and the stored level is `maximal`
- **THEN** both hooks resolve `light`

#### Scenario: A hook that never reached the service keeps today's resolution
- **WHEN** no level was ever stored for the client, in an install for a local vault
- **THEN** the hooks resolve from the environment, then the machine configuration, then the default

#### Scenario: A cleared saved level stops outranking the machine configuration
- **WHEN** the stored level is `maximal`, the machine configuration says `light`, and the prompt hook's next session fetch says that no saved level is in force
- **THEN** the hooks drop the stored level and run at `light`

#### Scenario: A stored level that no fetch renewed for a day stops outranking the configuration
- **WHEN** an install for a local vault holds the stored level `maximal`, no fetch or tool result has renewed it for more than one day, and the machine configuration says `light`
- **THEN** both hooks resolve `light`

#### Scenario: A stored Off still lets a later level arrive
- **WHEN** the stored level is `off` and the person then saves `light`
- **THEN** a prompt hook session fetch within five minutes stores `light`, and the hooks run at `light`

#### Scenario: A stored Off asks at most once every five minutes
- **WHEN** the stored level is `off` and the hook home received it less than five minutes ago
- **THEN** the prompt hook injects nothing and makes no session fetch

#### Scenario: A stored Off dated in the future holds until the service answers
- **WHEN** the stored level is `off`, its receipt time and file time are later than the hook's clock, and the service cannot be reached
- **THEN** the prompt hook injects nothing and both hooks resolve `off`

#### Scenario: A stored Off whose file time is in the future still asks
- **WHEN** the stored level is `off`, its file time is later than the hook's clock, and the person has since saved `light`
- **THEN** the next prompt hook session fetch stores `light`, and the hooks run at `light`

#### Scenario: A fetch that carries Off marks nothing as shown
- **WHEN** a prompt hook session fetch carries the saved level `off` with session context
- **THEN** the prompt hook injects nothing and keeps its continuity token and delivery markers unchanged
