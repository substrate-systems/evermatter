## Context

The retrieve hook in native MCP activation mode runs on `UserPromptSubmit`. It sends one `recall_context` request with an empty turn and the header `x-evermatter-hook-session` (the session fetch). It joins that request against `SESSION_CONTEXT_BUDGET_SECONDS` (0.8 s) and injects the map, stance, skills and domain profile blocks that the service served (`_fetch_context(..., session_only=True)`). On a timeout, it injects the native activation text alone. After repeated timeouts, the hook pauses the fetch for that session.

The service compiles the session fetch under `ACTIVATION_DOOR_BUDGET_SECONDS` (6 s) and finishes a compile whose client has gone away. A compile can take several seconds when the service is busy, and a first prompt whose fetch runs past 0.8 s starts without the user's goals.

Claude Code hook behaviour, from its hooks reference and checked on Claude Code 2.1.347:

- A synchronous `SessionStart` hook holds the first prompt until the hook finishes. Its `additionalContext` reaches the model before that prompt.
- A hook with `async: true` delivers its `additionalContext` on the next turn after it exits. A test showed that an async `SessionStart` hook that ended before the first prompt still delivered its context on the second turn.
- The default hook timeout is 600 s, and an entry's `timeout` field sets its own limit.

The checkpoint hook clears the session's continuity token and map state on every lifecycle event (`_clear_activation_token`), compaction included. After a compaction, the next prompt fetch therefore asks for every block again, under the 0.8 s budget.

## Goals / Non-Goals

**Goals:**

- A session's first prompt carries the session context whenever the service answers within the service's own budget.
- A compaction, `/clear` or resume gives the agent the session context again.
- Prompt fetches keep their budget and their back-off.

**Non-Goals:**

- Making the service faster. The session fetch is slow mostly because the service process is busy. That work belongs to the service's own latency changes.
- Selecting goals from the user's first turn. At session start there is no turn. Subject-driven selection stays with prompt fetches and with the agent's own `recall_context` calls.
- Clients without hooks. This change reinforces delivery for Claude Code and Codex through their hooks. It does not change what a connector-only client receives; that client still depends on the agent calling `recall_context`.
- The Claude Code plugin and the Cloud plugin editions. The plugin's hooks carry no activation mode, so the hook resolves to `off` there unless the person sets the environment; an entry would cost an interpreter start at every session start and deliver nothing. The Cloud editions ship without the local credential module, so their retrieve hook has no REST lane.

## Decisions

### 1. A synchronous `SessionStart` entry for the retrieve hook

The installer registers the retrieve hook on `SessionStart`, for Claude and for Codex (decision 6), with no matcher, so it runs for every source (`startup`, `clear`, `compact`, `resume` and any later source such as `fork`). The entry runs the retrieve hook with `--session-start`. It is a separate entry from the existing refresh entry (`--refresh-event SessionStart`, matcher `compact|resume`), which records task-refresh state and returns before any session context. Each entry keeps one job.

The entry's client `timeout` is 10 s, which leaves room above the fetch budget for the interpreter start and imports. The installer tells this entry apart from the other retrieve entries by its `--session-start` flag, so the refresh entry on the same event and this entry never replace each other, and the hook check reports each one. Installing another mode removes the entry, because its command names native activation.

Rejected: `async: true`. The context would reach the model only on the second turn, which misses the first prompt.

Rejected: putting the fetch in the refresh entry. That entry has a different job and a 5 s timeout. It would also have to widen its matcher to `startup` and `clear`.

### 2. The budget: `SESSION_START_BUDGET_SECONDS` = 7 s

The value is the service's activation budget (6 s) plus 1 s for credential discovery and loopback transport. The budget starts in `_fetch_context`, after the interpreter has started; the client timeout covers that start. With this value, the hook does not abandon an answer that the service delivers within its own budget.

A shorter budget would lose more answers and save little: the wait matters only when the first prompt arrives before the fetch ends. Many first prompts come from a person who is still typing, and the fetch runs during that time. Who pays: a session whose first prompt is sent at once, such as `claude -p` and a harness that starts a session with its prompt, waits for the whole fetch on every run, up to 7 s. A person who types for a few seconds pays the part of the fetch that outlasts the typing. Every session start also pays the interpreter start, a fraction of a second, even when no service runs. Claude Code's documentation states that the prompt waits for synchronous SessionStart hooks after a start and after `/clear`; task 3.4 checks the order after a compaction.

The prompt budget stays 0.8 s, because every prompt pays it.

### 3. The fetch: the existing session fetch, without a token

The session-start path calls `_fetch_context(session_id, data, "", session_only=True)` with the session-start budget. It sends no continuity token, because a session start begins a new run of turns and the agent holds no block yet. It then writes the returned token, the map generation and the stance generation exactly as a prompt fetch does. The next prompt fetch is therefore answered `unchanged`, and the hook injects no block twice.

The output is one JSON object with `hookEventName: "SessionStart"` and the rendered blocks as `additionalContext`. The rendering is the prompt path's rendering, which starts with the session-context data header. The native activation text is not added at session start: the prompt path adds it on every prompt.

The checkpoint hook may clear the token on the same `compact` or `resume` event, after this fetch wrote it. The next prompt fetch then asks for every block again, and it injects them again if it finishes within its budget. That repeat is harmless, and the race is not worth a lock between two hooks.

A `hook_cadence_only` answer, a missing lane or an unusable answer injects nothing and writes no block state, as on the prompt path.

### 4. No back-off

The session-start fetch has no back-off of its own and does not touch the prompt back-off. The service's activation door abstains at stage boundaries past its own budget, so most answers arrive within the 7 s budget; a session start whose fetch runs longer waits the full 7 s and gets nothing, as today. A back-off that shortened later session-start fetches to the prompt budget would miss nearly every one, renew itself on each miss and keep the delivery off for as long as sessions keep starting.

### 5. The goals first, within the client's cap

Claude Code caps one hook's `additionalContext` at 10,000 characters. A longer string reaches the agent only as a file path and a 2,000-character preview, and Claude Code does not ask the agent to read the file. A session context with a long skills list can pass that cap, and the profiles used to render near its end. The agent then sees a preview that holds only the capture policy, and it does not know its goals. The prompt fetch renders the same way.

The hook therefore renders the profiles and registers first and the skills last, and it keeps the whole context within the cap. Over the cap, parts give way in a fixed order: the skills' descriptions, the longest part and one that `recall_context` also lists; the agenda, which renders again on each turn; the stance, by whole lines; the map, down to its floor (its ref, the count left out and the overflow routes), which still counts as seen; the upkeep; and last the registers and the profile lines. Each step measures every part still shown, and the skills then fill the room that is left. A context that lost any part ends its session block with one line saying that `recall_context` serves it all. The prompt path reserves room for the activation text and the short lines appended after it. The names of the skills stay until only the goals are left, because an agent that never saw a name cannot know that the skill exists. They take at most 600 characters, and the line counts the names that it leaves out. A client can also list the skills itself through the MCP skills extension, but that list can arrive after the first answer, and a scripted run may not get it.

The price: the returned token marks the blocks as held, so a part cut here stays unseen until the next compaction or a change of that block, unless the agent calls `recall_context`. Fitting under the cap is still better, because over the cap the agent sees none of the blocks.

Codex 0.177.4 has its own cap: 2,500 tokens of four UTF-8 bytes, so 10,000 bytes (`output_spill.rs` and `truncate.rs` in its source). It shows only the head and the tail of a longer text, and the hook's cut line would not say so. The hook therefore counts the same number in the client's unit: bytes on Codex, characters on Claude Code. Bytes on both would leave a person who writes in a non-Latin script a third of the room on Claude Code. This also corrects Codex prompt fetches, which counted characters.

### 6. Codex gets the entry, and its first prompt waits for it

Codex 0.177.4 runs `SessionStart` hooks at the start of the first turn and waits for them before it records the user's message (`run_turn` and `run_pending_session_start_hooks` in its source). In the Codex sessions read for task 3.2, a short hook's context came before the first user message. A hook that runs for seconds is tested on the real client in task 3.7. So the installer registers the same entry for Codex.

The cost differs from Claude Code. Claude Code starts the hook when the session opens, so the fetch runs while the person types. Codex starts it after the person submits the first prompt, so that prompt waits for the whole fetch: at most the 7-second budget and the hook's own start. The same wait follows a resume, a clear and a compaction between turns. A compaction inside a turn pauses that turn for the fetch. Other prompts keep the 0.8-second budget. The wait is the price of a first answer that holds the project's goals.

The sessions read do not show the Codex editor extension separately, so its behaviour is not claimed. The Codex refresh entries and checkpoint entries do not change.

## Alternatives considered

- **The service keeps the answer that the hook abandoned, and the next fetch reuses it.** Serving a kept answer still runs the service's freshness, readiness and guard stages, under the same contention. Under contention, that reuse cost alone can pass 0.8 s. The first prompt would also still miss.
- **A longer per-prompt budget.** Every prompt would pay it.
- **A faster skills stage.** The skills stage is the largest single stage of a slow session fetch. In a quiet process, the same compile takes a small fraction of that time. The time goes to a busy process rather than to the skills code, so a skills-only change would not bring the fetch under 0.8 s.
- **An async `SessionStart` hook.** It delivers on the second turn (Decision 1).

## Risks / Trade-offs

- **The first prompt can wait up to 7 s** when it is sent at once and the service is slow.
- **One more compile per session start** on the service. The session fetch replaces the first prompt's full compile, which the hook abandoned before, so the service compiles about as often as today.
- **A compaction or resume can inject the session context twice** when the checkpoint hook clears the token after this fetch. The blocks are small and carry their own data header.
- **A Codex prompt always waits for the fetch** after a start, resume, clear or a compaction between turns, such as a manual one, because Codex runs the hook after the prompt is submitted (decision 6). After an automatic compaction inside a turn, the running turn pauses for the fetch instead.

## Proof plan

- Hook tests against a stand-in REST transport that answers after a set delay: an answer inside the budget is printed as `SessionStart` context with the capture policy first and stores the token; the first prompt then sends that token and repeats no block; a late answer prints nothing, writes no block state and leaves the prompt back-off alone; `off` and the disable switch send nothing; no lane costs no wait.
- Installer tests: one Claude entry with no matcher, the flag and `timeout` 10 beside the refresh entry after two installs, the hook check passing, removal on a working-set install, and the same for Codex.
- Hook test for Codex: a context with multi-byte text stays within the cap in bytes and ends with the cut line.
- End to end on interactive Claude Code with the built hook and a running service, at start and after `/compact`: the first answer names a goal line from the project's profile.
- End to end on Codex with a hook that takes seconds (task 3.7): the first prompt waits, the first answer names a goal line, and the context arrives whole. The measurement below reads Claude Code only, so this is the Codex evidence.

## Measurement: before and after on one instrument

The instrument reads Claude Code transcripts of sessions whose working folder belongs to a project with linked repositories. A session counts as delivered when the project's goals block reaches the agent before the first model reply, in hook context from either the `SessionStart` or the `UserPromptSubmit` hook, or in a `recall_context` result. The same reader runs over the same kind of window before and after the release.

- Before and after: the same reader, unchanged, over a window before the release and a window of the same length after it. The reader already counts a goals block in any hook context before the first model reply, so it counts a session-start delivery the same way as a prompt delivery.
- Pass line: at least 60% of those sessions delivered. A full session fetch on a busy deployment finishes within the budget in most cases; the margin covers sessions with no lane and service restarts.

## Open Questions

- None. Task 3.7 tests the Codex wait that decision 6 reads from the source.
