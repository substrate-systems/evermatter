## Context

What the client does was observed on Antigravity CLI 1.6.3 on Linux, with a stand-in model, or read in its documentation on 24 December 2026 (https://antigravity.google/docs/hooks). The Antigravity App is documented alike and was not run.

- **Events.** `SessionStart`, `PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse` and `Stop`. There is no event at the end of a session and none before the conversation is shortened.
- **`SessionStart`** fires at the first message and after `/clear`, not when a conversation is resumed.
- **`PreInvocation`** fires before every call of the model, in helpers too. Its counter returns to 0 when a helper finishes, so 0 does not mean a new message.
- **Added text.** Both events accept `injectSteps`. One step holds up to 48 KiB. The text stays in the conversation until the client shortens it, and is lost then.
- **`Stop`** can continue the turn with a reason, ten times. It carries no last reply and no list of helpers, only `fullyIdle`.
- **The transcript.** `transcriptPath` names the full log. A row holds its type, its source, a time and its text or tool calls. A tool result carries no call id. The parent's log holds each helper's last message in full. The address that it gives for the helper's log is a shortened copy, and the full log lies beside it.
- **A bad reply is ignored without a message.** So is a hook that fails.

## Goals / Non-Goals

**Goals:** what Evermatter's hooks do in Claude Code, they do in Antigravity, on the same words. Each part is proven on the real client before the release.

**Non-goals:**
- A checkpoint before the conversation is shortened. There is no event, and Antigravity's own summary names its log.
- A hook at the end of a session. The recap ask at the end of a turn covers it.
- The profile at a start on Cloud (see the proposal).
- The portable hook format of the Agent Plugins standard. It has an event for each message, but it gives no transcript and no `fullyIdle`, and a plugin can use only one format.

## Decisions

### 1. One module translates, the shared hooks decide

`evermatter_antigravity.py` handles `SessionStart` and `PreInvocation`. It turns the payload into the one that the retrieve hook knows, calls that hook's functions in the same process, and turns their text into `injectSteps`. It holds no wording and no rule on levels. So a later change of a text reaches Antigravity by itself.

It answers `{}` when there is nothing to add, also after any error, because an empty reply is not valid there.

**Alternative:** teach the retrieve hook the second payload and reply format. That hook has several entries already, and each would need the branch.

### 2. A person's message is the last row that a person wrote

The module acts only in the root conversation. It reads the transcript from its end to the last row of type `USER_INPUT` with source `USER_EXPLICIT`, and keeps that row's index for the conversation in its state folder. A new index is a new message. So the text comes once per message, whatever helpers and tool calls follow. It uses the retrieve hook's own test for typed text, so a command or a machine message gets nothing.

The search reads at most the last 4 MiB. When no such row is there, the module adds nothing and changes no state: a text that comes at every model call would be worse than one that is missing, and the always-on rule still holds.

**Alternative:** the counter 0. It would repeat the text whenever a helper finishes.

### 3. After a shortened conversation the context comes again

A row of type `CHECKPOINT` that is newer than the last one seen means that earlier added text is gone. The module then clears the marks that say which context the conversation holds, as the checkpoint hook does for Claude Code, and sends the start text again before the next model call. This applies to self-hosted use, because Cloud has no start text. The activation text for the current message is sent again too.

### 4. The always-on rule stays

The plugin keeps its rule with the activation text. An older client has no such hooks, and a failing hook is silent. The cost is that a person's message carries the text twice, the rule and the hook. The live run compares a conversation with both and one with the rule alone. If the rule alone recalls as often, the hook sends only what the rule cannot know: the saved level and a waiting reminder.

### 5. The capture hook reads the transcript through one reader

A reader yields each row of Antigravity's log in the shape that the capture hook already reads: who spoke, the text, the tool calls, the results. A result without an id belongs to the oldest open call of the same step group. When calls and results of a group do not match in number, the reader gives none of them an outcome, so no landing and no proof is claimed.

`Stop` then has the reply and the tools, so the reminder after a landing and the length rule at `maximal` work as in Claude Code. The wording and the timing are the shared ones.

### 6. The file check runs when everything is idle

`Stop` with `fullyIdle` false names nothing. With it true, no helper runs. The check reads the parent's log, takes each helper's address from it, and reads the full log beside the shortened one. If the full log is not there, it reads the helper's last message from the parent's row and claims no proof from that helper.

A report's relative path counts from the conversation's workspace folder. All rules on which file counts stay: no file in a git tree, none that the person already had, at most two namings.

The list of files lies beside the transcript, as in Claude Code. If the client asks for permission to read there, the test shows it, and the list moves into the hook's state folder.

### 7. Self-hosted: `install-hook --client antigravity`

The installer writes the scripts below `~/.gemini/evermatter-hooks/` and its entries into `~/.gemini/config/hooks.json`. It leaves other entries as they are, and `check` and removal work as for the other clients. The hooks find the local service and its key as they do in Claude Code. When the Cloud plugin is installed too, the installer says so and stops, because each message would then get two texts.

The installer is not part of `evermatter setup` in this release.

### 8. The plugin says when it is old

Antigravity updates a plugin by itself only when it came from its Marketplace. The tool-result hook sees the server's version in the reply of `read_instructions`. When the plugin's own version is lower, the next message gets one line for the assistant to pass on: the version, and the command that updates the plugin. It comes once per server version. The hooks still send nothing over the network.

**Alternative:** ask GitHub for the newest release. The hooks would then make a network call that the readme rules out today.

### 9. Proof

- **Unit tests** hold recorded rows and payloads of the real client, with invented content.
- **A client test** starts the real `agy` in a throw-away home against a local stand-in for the model and for the Evermatter server, with no outside network. It is skipped where `agy` is not installed. It shows: the text once per message with a tool call and a helper in between; the start text at the start and after a shortened conversation; the reminder after a landing; a helper's file named, and not named again once it is kept; nothing at level `off`; a hook that crashes leaves the conversation alone.
- **The live run** uses the real model and one made-up note. It shows a recall without being asked and a save, and it answers decision 4.

## Risks / Trade-offs

- **The log format is not a documented interface.** A changed row type makes the reader find nothing. The hook then falls back to today's behaviour: the recap ask, and the always-on rule. The client test names the version that it ran on, and it runs again before each release that touches these hooks.
- **`PreInvocation` runs before every model call.** Between messages the module only compares two numbers. Its time is measured on the client, and it must stay below a tenth of a second at the median.
- **A person who updates must review the hooks** when the plugin came from the Marketplace. The hooks therefore ship before the plugin is listed.
