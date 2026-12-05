# Proposal

## Why

An owner skill that lives in Evermatter is easier to set up than a client's own skill. The owner or an agent writes one `SKILL.md` page, from any client, and the next recall offers it. Nothing is installed or copied per machine, and the skill follows the owner's edits and switch-off on every client.

Today it is less capable than a client's own skill in four ways:

1. **The agent sees less of it.** A client lists its own skills with their descriptions on every request. Claude Code, for example, shows up to 1,536 characters of each description within a listing budget of about 1% of the context window. The catalogue shows each Evermatter skill once per conversation, cut to its description's first sentence and at most 200 characters. The fit conditions ("Use when ...") often sit after that cut.
2. **It drops out of view on later turns.** When task discovery reaches a skill on a later turn, recall names it without its description, because the catalogue is assumed to be in view. After a compaction, or many turns later, it is not.
3. **The client does not list it.** A client's own skill sits in the client's skill list, where the agent uses it on its own and the person calls it by name. An Evermatter skill is reached only through the catalogue, a search or a discovery lead.
4. **Its files are hidden.** A client's own skill points at its `references/` and scripts. An Evermatter skill's folder can hold the same files, but the agent learns of them only if the body names them.

The hook's native-activation mode also shows the catalogue without the `next_action` pointer that the MCP door adds.

## What Changes

- **Whole descriptions.** A skill item's `summary` carries the skill's whole description. Collections keep their one-sentence summary. The catalogue's shipped bound rises from 3500 to 8000 characters, the hook's existing cap.
- **Descriptions on later turns.** A skill that discovery reaches on any turn arrives with its description, so the agent can judge fit when the catalogue is out of view. Discovery adds no model call.
- **Skills through the MCP skills extension.** The server serves each visible, live skill through the final MCP skills extension (SEP-2640). Claude Code and claude.ai, which support it in beta, then list Evermatter skills beside their own: the agent uses one when it fits, and the person can call it by name. A caller with a restricted view keeps the catalogue route.
- **Folder files in the skill block.** The skill block lists the files in the skill's folder, so the agent can load a reference or read a script when the skill calls for it.
- **A pointer on the hook.** The hook's native-activation render adds the `next_action` line when the catalogue arrives.
- **Use evidence.** The use report counts a skill read through the extension as `extension_reads` until the check on the installed service (task 4.4) shows that a read is a use; then it counts them as `invoked`. It says that the service cannot see a client's own skills.

This change makes each offer as complete as a client's own skill, and it reaches later turns without a model call. It leaves two gaps open, which its proof measures:

- An agent that makes no Evermatter call with the turn sees no lead descriptions. Where the hook runs in native-activation mode, its session call sends no turn, so lead descriptions arrive only when the agent recalls with the turn itself.
- No per-turn model judgment is added. The judgment's recorded results are in the archived change `deliver-session-context-and-skills`, and the latency bar is in the design, D6.

## Capabilities

### Modified Capabilities

- `vault-skills`: whole descriptions and the catalogue bound, descriptions on skill leads, skills through the MCP skills extension, folder files in the skill block, the hook pointer.
- `method-use-evidence`: `invoked`, and the limits that the report states.

## Impact

Code: `skills_context` (descriptions, bound), `context_task` (skill leads), `skill_block` (files), `skill_findings` (name format), `server` (the skills extension), the retrieve hook's native-activation render and its plugin copies, `served_context` and `method_use` (evidence), and the scaffold's activation conventions.

The change adds no model call, ranker, threshold, word list or vocabulary. The author's description stays the only text that decides fit, and the agent decides, as it does for a client's own skill.

Undo: revert the change. It migrates no stored data. The invocation rows it adds are additive, and a reverted build leaves them unread (design, D7).
