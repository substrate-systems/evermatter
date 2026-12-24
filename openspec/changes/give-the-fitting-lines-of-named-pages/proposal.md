# Proposal

## Why

A recall names the right page more often than it gives the answer. The reply holds titles, links and short descriptions, and the line that answers the request stands further down on the named page. The agent often answers from what the reply holds and says that memory has nothing. The reply's next step does not help: on a turn that lists the skills it points at that list, not at the pages that the recall just found.

A small test gave agents the best word matches of the named pages in place of the reply. Far more answers were right, from much less text, and an answer was right whenever the needed line was fully shown. The test also showed the cost: a part of a fact misled some answers, and some got worse because the lines had replaced the rows and positions of the reply.

## What Changes

- **A recall gives fitting lines of the first pages that it names.** A new block `page_lines` holds, for each of up to eight named pages, its first lines and the lines that share the rarest words with the request.
- **A line is a whole list item or paragraph.** One that is too long is cut between sentences and marked. Each page says whether it holds more than is shown.
- **The strongest lines come first.** The block holds at most 6,000 characters, 3,000 on a later turn, and gives no line twice in a conversation while it has not changed.
- **The skills list makes the room.** When lines are left after the last access check, the list takes the short form that a short reply already uses: the items that fit the turn, a count and the calls that list the rest. Rows, positions, rules and leads stay as they are.
- **The next step points at the lines.** It names a skill that fits the turn first. Then it says to answer from a line that settles the request, and to open the page before relying on a part or saying that memory does not hold it.
- **A line keeps its standing.** A replaced, expired, unsure or disputed line says so. A caller gets no line that a read of the page would withhold.
- **It ships off.** One setting switches the block, the short list and the next step together, for both engines.

## Capabilities

### Modified Capabilities

- `context-activation`: a recall gives fitting lines of the pages that it names, and a next step for them.
- `vault-skills`: the catalogue takes its short form on a turn that gives lines.

## Impact

- `src/evermatter/page_lines.py` (new) builds the block at the end of the activation, before the terminal filter. `commands.op_activate_context` calls it once. The room is made after the filter.
- `recall_summary` keeps the block with its marks in the compact reply, `recall_fit` lets it yield before the rows, `read_next_action` gains one state, and the continuity token holds digests of given lines.
- The hook that prints a recall into a session prints the lines.
- The engine gains the same part in `native/read-engine/src/recall/lines.rs`. Until it exists there, an activation with the setting on is served by Python.
- No tool argument and no stored format changes.
- Out of scope: which pages a recall names, and a search for lines across the whole memory.
