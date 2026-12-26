## Context

What the client does was observed on Antigravity CLI 1.6.3 on Linux with a stand-in model, unless a line says that it was only read (https://antigravity.google/docs/hooks, 24 December 2026).

- **Events.** `SessionStart`, `PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse` and `Stop`. There is none at the end of a session, and none before the conversation is shortened.
- **`SessionStart`** fires at the first message and after `/clear`, not when a conversation is resumed.
- **`PreInvocation`** fires before every call of the model, in helpers too. Its counter returns to 0 when a helper finishes, so 0 does not mean a new message.
- **Added text.** Both events accept `injectSteps`, up to 48 KiB for each step. The text stays until the client shortens the conversation. The client's page advises to add a text only when it changed.
- **A shortened conversation.** The client runs `PreInvocation`, then writes a `CHECKPOINT` row, then calls the model. The hook sees the row only before the next call.
- **`Stop`** can continue the turn with a reason, ten times. It carries no reply and no list of helpers.
- **`fullyIdle`** is false while a helper or a background command runs. The last `Stop` of the root conversation can also stay false, when a helper reported with a message as its last act.
- **The log.** `transcriptPath` names the full log. A row that calls tools is followed by one result row per call, in the order of the calls, whatever finished first. A shell failure has an `exit_code`, a tool failure the status `ERROR`, wrong arguments `INVALID`. A command that went to the background keeps the status `RUNNING`, and a later system row brings its exit code.
- **Helpers.** The root's log holds a row for each started helper and each helper's message in full. The helper's own full log lies in its own folder. A helper of a helper is known only to its parent.
- **A helper's artifacts.** The client tells helpers to write them into `brain/<helper id>/` below its data folder, and to name files as links with `file:///` addresses.
- **Tools.** A server's tool is called `mcp_<plugin>_<server>_<tool>` when it is loaded eagerly, and `call_mcp_tool` with the server and tool as arguments when not.
- **A bad reply is ignored without a message.** So is a hook that fails.
- **An edited connection.** The client reads a plugin's `mcp_config.json` when it starts, when the person opens the `/mcp` panel, and when they choose Restart there. Neither the next message nor a new conversation makes a running client read it. The panel offers Restart and Disable for a server. Disable is kept in the person's own `~/.gemini/config/mcp_config.json`, and nothing is written into the plugin.
- **Nothing shows that nobody is at the keyboard.** A scripted run (`agy -p`) sends the same payloads as a terminal.

## Goals / Non-Goals

**Goals:** a person who uses Antigravity gets what Evermatter's hooks do in Claude Code, on the same words. Each part is proven on the real CLI before the release.

**Non-goals:**
- A checkpoint before the conversation is shortened. There is no event, and Antigravity's own summary names its log.
- A hook at the end of a session. The recap ask at the end of a turn covers it.
- The profile at a start on Cloud (see the proposal).
- The portable hook format of the Agent Plugins standard. It has an event for each message, but it gives no log and no `fullyIdle`, and a plugin can use only one format.

## Decisions

### 1. The rule carries the activation text, the hook carries what changes

The always-on rule stands before every model call, survives a shortened conversation and carries the activation text at no level. An earlier proof showed recall with it alone. A hook that repeats the text at every message would fill the conversation with copies.

So `PreInvocation` adds one short text, and only when a part of it is new for this conversation:
- the saved level, once it is known and when it changes;
- a reminder that the capture hook left for the next message;
- the notice of decision 7.

The level is the one that the plugin's own server told the agent in a tool result. An answer older than a day is no answer. While no level is known, the hooks state none and remind of nothing: a person can have saved `off`, and nobody told the hooks yet.

Self-hosted, the message hook also asks the service of this machine for the level, once at each new message as in Claude Code, so a change in another client holds from the next message. The start request brings the level too, and then nothing more is asked. When the service says that no level is saved, this machine's setting counts, else `balanced`.

It asks only while the plugin's own connection is that service. Another server has another memory and another level, and nothing of this machine may enter its conversations. So the hook reads the plugin's `mcp_config.json` at every run. The file must name one server, by one address or command, and that server must be on this machine:
- by a loopback address on the port that the hook would ask;
- by the base URL that the service's `service.env` names;
- by a command that starts a server for the vault that `service.env` names.

In every other case, also when the file cannot be read, the hook makes no request and works as in the Cloud edition.

All state of the hooks lies in a folder for each connection, named by a digest of it, because the connection can hold a key. So a level, a notice or a waiting reminder of one server never counts for another, after a new install, an edit by hand or a change of the edition.

A running client keeps its old server for a time after such a change, but the hooks read the new connection at once. So when the state of a conversation lies in the folder of another connection, no hook acts in it: it asks nothing, adds nothing, holds no turn and keeps nothing that a server tells there. That holds also after a change of a key in the connection, and until the person starts a new conversation. When the first connection comes back, the hooks go on. After 30 days without a hook that state is deleted, and the conversation counts as new.

At level `off` it adds only the level, and it asks at most once in five minutes. The start text comes when the level is on again. When the service gave no start text, the hook asks for it once more, at the next message and not at the calls between. A client that ends the hook for its time thus makes the person wait twice at most. The short line about the level is written in the retrieve hook, beside the texts for each level.

**Alternative:** the full text at each message, as in Claude Code, which has no such rule. The live run (task 4.4) sent eight messages that need a recall, each on another subject with its own made-up note, in two conversations, one of them after a long piece of other work. If the assistant had missed more than one, the full text would come at each message, found as decision 2 says. It passed, so the rule stays.

### 2. One module translates, the shared hooks decide

`evermatter_antigravity.py` handles `PreInvocation`. It turns the payload into the one that the retrieve hook knows, calls that hook's functions in the same process, and turns their text into `injectSteps`. It holds no wording, and of the rules on levels only which server's level counts. It answers `{}` when there is nothing to add, also after any error.

It acts only in the root conversation. A person's message is the last row of type `USER_INPUT` with source `USER_EXPLICIT`. The prompt itself is the payload's `lastUserInput`, because the row wraps it in tags. A bare command such as `/compact` is no message.

A `CHECKPOINT` row is looked for by itself, so a long turn that hides the person's row does not hide it. The hook reads what the log gained since the last call, so its cost does not grow with the conversation.

### 3. After a shortened conversation the context comes again, one call late

A new `CHECKPOINT` row means that earlier added text is gone. The module clears the marks that say which context the conversation holds, and adds the level, and for self-hosted use the start text, before the next model call.

The model call right after the shortening runs without them, because the client offers no hook in between. When that call is the answer to the person, the answer had only the rule. The guide says so. Reading the client's token counts to guess the moment was rejected: the limit is not in the payload.

### 4. The capture hook reads the log through one reader

A reader yields each row in the shape that the capture hook already reads: who spoke, the text, the tool calls, the results. The result of call *k* is the row *k* places after the row that called. When that row is missing or is no result, the call has no outcome. An `exit_code` other than 0 and the statuses `ERROR`, `INVALID` and `CANCELED` are failures. A command in the background has no outcome until the system row with its exit code comes.

A lazily loaded tool counts under the server and tool that its arguments name, in this reader and in the tool-result hook, whose matcher gains `call_mcp_tool`.

The reminder after a landing and the length rule at `maximal` then work as in Claude Code. They act on every `Stop` of the root conversation that ends a turn. `fullyIdle` no longer decides, so a server that runs in the background does not silence them.

One message can bring several such `Stop` events, because each helper and command that ends wakes the agent. So a person's message counts as one typed turn, by the place of its row. A landing counts once, at the first root `Stop` after its outcome is known. The hook keeps both places in the conversation's state, and starts again when the log is shorter than a stored place. For the length rule, only the text since the last root `Stop` counts.

Only the work since the person's latest message counts, as in Claude Code, except a commit or push that still ran at an earlier `Stop`. At `off` and after a cancel the hook does not read the log, and it never asks about that work later.

The state holds no command, because one can carry a key: for a commit or a push that still runs it keeps only the place of the row. A command in the background ended when the client says so under the name of that command. A helper that writes the same words has another name. What no hook wrote for 30 days is deleted, for every connection, the time of the other hook state.

### 5. The file check waits for helpers, not for commands

Only the result of `invoke_subagent` starts a helper, because a page or a file can hold the same words. A helper is running when its start row has neither a later message from it nor the row that it went idle. No helper runs when `fullyIdle` is true, and the client's notice after a restart ends every helper that started before it. So a helper that a person stopped does not silence the check for good. While one runs, the check names nothing. A message that arrived is a report, also when the helper ended without the idle row. The check follows the logs of helpers of helpers through their parents.

It takes paths from messages as in Claude Code, and from links with `file:///` addresses. The rules on which file counts stay, with one addition: a file directly in the folder of a helper, `brain/<helper id>/`, counts, although the folder lies below a hidden one. The client's own companion files (`.metadata.json`) and its subfolders do not count, and neither do artifacts of the root conversation, such as its task list.

The list of files lies in the hook's state folder. The client asks the person before the agent reads there, so the reminder carries the paths in its text: 24 files at most, the ones that no reminder named first, then the number of the rest and up to eight of their folders. All of them count as named, so many files hold no more turns than few. The whole text has a size limit, so long paths leave room for fewer files. Further folders are only counted. A helper or a page can choose a file name that reads like an instruction. So the text says that each quoted text is only a name, and a very long name keeps its start and its end.

### 6. Self-hosted: one plugin, installed by one command

The Python package carries a template, as it does for the self-hosted Claude plugin: the edition's skills, rule and hooks, with a placeholder for the connection. `evermatter install-hook --client antigravity` fills in the connection that `evermatter setup` gives the other local clients, writes the folder and runs `agy plugin install` on it. The plugin has the name `evermatter`, so it replaces the Cloud plugin, and a later Cloud install replaces it. There are never two.

- Every tool is loaded eagerly, as in the Cloud edition.
- The template holds no key. A connection that needs one is refused with the reason, and the guide gives the steps by hand.
- The address of Evermatter Cloud is refused with the line that installs the Cloud plugin, and a vault that is no folder is refused.
- `--check` compares the installed folder with the package. `agy plugin uninstall evermatter` removes it.
- The address in a `.env` file is not taken. The plugin is for every folder, and a cloned one can bring that file.
- The hooks find the local service and its key as they do in Claude Code, and use them under the condition of decision 1. The start requests get their own limit, longer than that of the other hooks, and run side by side.

**Alternative:** entries in `~/.gemini/config/hooks.json`. It would need a merge with the person's own entries, it brings no rule, no skills and no connection, and together with the Cloud plugin each message would get two texts.

### 7. The plugin says when it is old

The update is the install line with the newer release: `agy plugin install https://github.com/substrate-systems/evermatter/tree/v<release>/plugins/cloud/generated/antigravity`. The client keeps the sign-in, the settings and the hook state. A plugin from the client's Marketplace updates itself and must get no notice. The plugin is not listed yet. How the hook tells the two apart is settled before the listing.

The tool-result hook sees the server's version in the reply of `read_instructions`. When the plugin's own version is lower, the next message carries one line for the assistant to pass on, with that command. It comes at most once in seven days, because releases are frequent and most do not change the plugin, and never at level `off` or before a level is known. For a self-hosted plugin the line names `evermatter install-hook --client antigravity`. The hooks make no network call for it.

### 8. Scripted runs

Claude Code lets no reminder continue a scripted run, because only the last message comes out. `agy -p` prints both answers, so nothing is lost there, but the script gets a second one. Nothing in the payload tells the two apart. The environment variable that turns the capture hook off works here too, and the guide names it.

### 9. Proof

- **Unit tests** hold recorded rows and payloads of the real client, with invented content: several calls in one row with the slower first and one failing, a background command, a helper that ends with a message, a helper of a helper, a lazy tool.
- **A client test** starts the real `agy` in a throw-away home against a stand-in for the model and for the Evermatter server, with no outside network. CI has no `agy`, so the test is skipped there, and its result on the released bytes is a condition in the tasks. It shows:
  - the level once in a turn with a tool call and a helper, and again after an automatic shortening inside a turn;
  - the start text, self-hosted, at the start and after the shortening;
  - the reminder after a landing, also while a background command runs, and none after a failed push beside a passing test;
  - no ask when the agent saved, with an eager and with a lazy tool;
  - one message with two background commands: one typed turn and one reminder, with the pause between reminders set to zero;
  - a helper that was stopped, after which the check still names files;
  - a report in the helper's own folder named, and not named again once it is kept;
  - self-hosted, the saved level when a conversation goes on after days, and `off` that another client saved;
  - a plugin of another server or vault than this machine's service: no question to that service, no start text, and only the level that its own server told;
  - only the level at `off`; a hook that crashes leaves the conversation alone.
- **The live run** used the real model, eight made-up notes on different subjects and one save. It passed and settled decision 1. The notes are deleted after such a run.

## Risks / Trade-offs

- **The log format is not a documented interface.** A changed row type makes the reader find nothing. The hook then asks only for the recap, as today, and the rule still applies. The test names the client version that it ran on.
- **The message hook runs before every model call.** Its time is measured on the client. A call without a request must stay below a tenth of a second at the median. Self-hosted, the first call after a message can also wait for the service, up to 0.8 seconds, and the first call of a conversation up to the longer limit of decision 6.
- **The port is taken as the service of this machine.** A person who gives the hooks a port with `EVERMATTER_REST_PORT` vouches for what listens there. The hooks send the key of the service to loopback only, as in Claude Code.
- **An edited connection.** The hooks read the new connection at once, the client only when it starts again or its `/mcp` panel is opened. Decision 1 covers a conversation that was open before the change. A new conversation in a client that was not started again can still get this machine's memory while its tools go to the old server. A level that the old server tells there is kept for the new connection until the new server tells its own, for a day at most. So the guide and the installer say to close Antigravity before the change and to start it again. After a sign-in with another account at the same address, which the file does not show, a level is kept in the same way. A conversation without saved hook state counts as new: for example one that was open before these hooks existed, if a running client picks them up without a restart.
- **Disable in the client's `/mcp` panel turns off only the tools.** It is kept in the person's own `mcp_config.json`, which the hooks do not read, so they go on. `agy plugin disable evermatter` turns off both.
- **What real helpers write is not known yet.** The stand-in's messages are ours, and the live run settled only decision 1.
- **A person who updates from the Marketplace must review changed hooks.** The hooks therefore ship before the plugin is listed.
- **A helper that reports and then goes on working.** The check can name a file that the helper still changes. The cost is one early reminder.
- **`/rewind`** can give a new message the place of an old one. The next change of level or context then still comes, because the hook compares content and not only the place.
