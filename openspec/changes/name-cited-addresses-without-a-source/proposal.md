## Why

A person pastes an article with its address and discusses it. The assistant saves a note that names the address, and sometimes never keeps the article as a Source. No reply tells the agent that the note cites an address which no Source holds. The article is gone when its site changes. This happens on every client, also on those without hooks.

The skill also still says that a file in the user's workspace needs no adoption. `keep-files-that-helpers-write` changes that rule for a helper's report, and clients without its hook learn of it only from the skill.

## What Changes

- **The reply to a saved note names cited addresses that no Source holds**, at most three, and says how to keep the text. Nothing is refused or blocked. An address is not named twice for a page, and a host whose addresses never become Sources goes quiet.
- **The engagement reference says that a helper's report is kept**, and limits its workspace exception to git working trees and the user's own files.

This change alters a reply text, and the port of the save replies to the other engine is not settled. So the line ships switched off, behind the setting `EVERMATTER_UNSAVED_ADDRESSES`, and the merge does not wait for the port. While the setting is off, every reply stays byte for byte as it was. The setting is turned on, and then removed, when both engines give the line.

## Overlap with active changes

- `keep-files-that-helpers-write` holds the changed adoption rule and the check on Claude Code. Neither change needs the other in order to work.
- `acquire-sources-from-links` owns saving a page by its address and the lookup of an address. This change asks for the one and reuses the other.

## Impact

- Specs: `durable-source-capture` (two added requirements) and `generated-artifact-adoption` (one). No requirement that another active change modifies is touched.
- Code: a new `src/evermatter/cited_addresses.py`, the step after a commit in `src/evermatter/semantic_writes.py`, the reply projection in `src/evermatter/mutation_terminal.py`, passive reads in `src/evermatter/lexstore.py`, the address reader in `src/evermatter/markdown_regions.py`, the setting in `env.example` and `docs/deployment.md`, one passage in the skill's `references/engagement.md`, and the generated copies.
- Size: the code is several times the first estimate of 110 lines, because of the memory, the passive index reads and the address reader.
