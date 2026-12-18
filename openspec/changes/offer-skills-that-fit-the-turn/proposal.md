# Proposal

## Why

An owner skill that lives in Evermatter is easier to set up than a client's own skill. The owner or an agent writes one `SKILL.md` page, from any client, and the next recall offers it. Nothing is installed or copied per machine, and the skill follows the owner's edits and switch-off on every client.

Today it is less capable than a client's own skill in two ways:

1. **The client does not list it.** A client's own skill sits in the client's skill list, where the agent uses it on its own and the person calls it by name. An Evermatter skill is reached only through the catalogue, a search or a discovery lead.
2. **Its files are hidden.** A client's own skill points at its `references/` and scripts. An Evermatter skill's folder can hold the same files, but the agent learns of them only if the body names them.

## What Changes

- **Skills through the MCP skills extension.** The server serves each visible, live skill through the final MCP skills extension (SEP-2640). Claude Code, which supports it in beta, then lists Evermatter skills beside its own (whether claude.ai's own chat does is checked in task 4.4): the agent uses one when it fits, and the person can call it by name. A caller with a restricted view keeps the catalogue route. A skill page or file that a release rule caps below full disclosure is not served, because a read hands over its complete bytes.
- **Folder files in the skill block.** The skill block lists the files in the skill's folder, so the agent can load a reference or read a script when the skill calls for it.
- **Owner findings.** Inspection reports a skill the extension withholds because of its name, front matter, folder limits, or a file it cannot open. It warns when the server lists more skills than a Claude client can show. It also reports long descriptions and the lower limits that apply on scanned connectors.
- **Malformed front matter.** The common YAML reader limits merge expansion. If the reader reaches its limit or rejects a value, catalogue and lexical refresh continue with the other pages. The extension and inspection also limit the work of representing a skill's front matter.
- **Use evidence.** The use report counts reads of skill pages as `extension_reads`. The installed check observes whether the client loads and follows a skill.

The skill leads and the hook's render are unchanged. The catalogue records the fold basis that built it (`context_catalogue.FOLD_BASIS`), kept apart from the search index's parser version, so only a change to how a fold reads page bytes refolds it. This change keeps the fold basis at 1, so an installed catalogue does not refold; it bumps the page-admission facts and parser versions once each.

No per-turn model judgment is added. The judgment's recorded results are in the archived change `deliver-session-context-and-skills`, and the latency bar is in the design, D6.

## Capabilities

### Modified Capabilities

- `vault-skills`: expose skills through the MCP skills extension and list their folder files. Report skills the extension withholds and limits set by the client.
- `method-use-evidence`: report `extension_reads` and its limits.

## Impact

The change also reaches governance and store reads, which reviewers treat as fragile surfaces:

- `page_admission.scope_reading` names no scope parents for a page with invalid front matter, so admission decides that page on its full path instead of the single-page proof, for every caller.
- `egress` takes the tombstone snapshot once per decision pass instead of once per page.
- The trusted `store_pages_meta` view exposes each page's row id, and inspection reads a bounded prefix of a stored body by that row id through a read-only blob handle on the same pinned connection.

The extension and inspection share the front-matter checks in `skill_serving`. Inspection uses bounded reads from `skill_files`. The two front-matter parsers in `vault` and `find_corpus` handle YAML construction errors at the parser boundary. The extension, skill block, and use report keep their existing registration and evidence paths.

The change adds no model call, ranker or threshold for deciding fit. The author's description stays the only text that decides fit, and the agent decides, as it does for a client's own skill. The client limits, with the file types a scanned connector passes and the dependency lock-file names, live in one data file, `claude_skill_limits.json`; the lock-file names go beyond what the client documentation lists.

Undo: revert the change. It changes no stored schema, and the invocation rows it adds are additive; a reverted build leaves them unread (design, D7). Applying it makes an installed store derive its page rows again, and a revert does so once more. The catalogue keeps its fold basis, so neither refolds it.
