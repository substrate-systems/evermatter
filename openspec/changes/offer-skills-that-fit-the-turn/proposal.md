# Proposal

## Why

An owner skill that lives in Evermatter is easier to set up than a client's own skill. The owner or an agent writes one `SKILL.md` page, from any client, and the next recall offers it. Nothing is installed or copied per machine, and the skill follows the owner's edits and switch-off on every client.

Today it is less capable than a client's own skill in two ways:

1. **The client does not list it.** A client's own skill sits in the client's skill list, where the agent uses it on its own and the person calls it by name. An Evermatter skill is reached only through the catalogue, a search or a discovery lead.
2. **Its files are hidden.** A client's own skill points at its `references/` and scripts. An Evermatter skill's folder can hold the same files, but the agent learns of them only if the body names them.

## What Changes

- **Skills through the MCP skills extension.** The server serves each visible, live skill through the final MCP skills extension (SEP-2640). Claude Code, which supports it in beta, then lists Evermatter skills beside its own (whether claude.ai's own chat does is checked in task 4.4): the agent uses one when it fits, and the person can call it by name. A caller with a restricted view keeps the catalogue route. A skill page or file that a release rule caps below full disclosure is not served, because a read hands over its complete bytes.
- **Folder files in the skill block.** The skill block lists the files in the skill's folder, so the agent can load a reference or read a script when the skill calls for it.
- **Owner findings.** Inspection reports a skill that a client cannot list: a name outside the Agent Skills format, a folder past the extension's limits, and more live skills than a Claude client lists per server. It also reports a description past 1,024 characters, of which recall offers only the first part, and, as information, a skill that a scanned connector cannot load for its size or file types; a server added with `claude mcp add` is not scanned and loads it.
- **Use evidence.** The use report counts a skill read through the extension as `extension_reads` until the check on the installed service (task 4.4) shows that a read is a use; then it counts them as `invoked`. It says that the service cannot see a client's own skills.

The catalogue, the skill leads and the hook's render are unchanged.

No per-turn model judgment is added. The judgment's recorded results are in the archived change `deliver-session-context-and-skills`, and the latency bar is in the design, D6.

## Capabilities

### Modified Capabilities

- `vault-skills`: skills through the MCP skills extension, the skill-name finding, folder files in the skill block, and the new requirement "A skill over a Claude client's limits is an owner finding".
- `method-use-evidence`: `invoked`, and the limits that the report states.

## Impact

Code: `skills_extension` (the extension, new), `skills_context` (the live-skill list that the catalogue and the extension share), `skill_block` and `skill_files` (files), `skill_serving` (the served skill, or why the extension withholds it, for the extension and the audit), `skill_findings` (name format, description length, folder limits, Claude client limits), `claude_skill_limits` (the client limits, in one data file), `server` (registers the extension), `served_context` and `method_use` (evidence), and the scaffold's audit reference.

The change adds no model call, ranker or threshold, and no list decides fit. The author's description stays the only text that decides fit, and the agent decides, as it does for a client's own skill. The client limits, with the file types a scanned connector passes and the dependency lock-file names, live in one data file, `claude_skill_limits.json`; the lock-file names go beyond what the client documentation lists.

Undo: revert the change. It migrates no stored data. The invocation rows it adds are additive, and a reverted build leaves them unread (design, D7).
