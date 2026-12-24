# Proposal

## Why

A recall names the right page more often than it gives the answer. The reply holds titles, links and short descriptions, and the line that answers the request stands further down on the named page. The agent often answers from what the reply holds and says that memory has nothing.

Since the default reply is cut to the size that the client asks for, the gap is wider. Status, notices and titles take most of that room, and little that states a fact is left.

A small test gave agents the best word matches of the named pages in place of the reply. Far more answers were right, from much less text, and an answer was right whenever the needed line was fully shown. The test also showed the cost: a part of a fact misled some answers.

## What Changes

- **A recall gives fitting lines of the first pages that it names.** A new block `page_lines` holds the lines of up to eight named pages that share the rarest words with the request, the strongest first.
- **A line is a whole list item or paragraph.** One that is too long is cut between sentences and marked. Each page says whether it holds more than is shown.
- **The cut to size stays as it is, and the lines come after it.** They take the room of leads: a page that gives lines is not listed a second time, and other leads shrink to their title and ref. When that is too little, the agenda shows its counts. Rules, rows, positions, limits and skills never give way.
- **The next step points at the lines.** It lets a listed skill that covers the turn go first. Then it says to answer from a line that settles the request, and to open the page before relying on a part or saying that memory does not hold it.
- **A line keeps its standing.** A replaced, expired, unsure or disputed line says so. A caller gets no line that a read of the page would withhold.
- **It ships off.** One setting switches the block and its next step together, for both engines.

## Capabilities

### Modified Capabilities

- `context-activation`: a recall gives fitting lines of the pages that it names, with a room of their own in a cut reply and a next step.
- `vault-skills`: on a turn with lines the next step names them beside the catalogue.

## Impact

- `src/evermatter/page_lines.py` (new) builds the block in `commands.op_activate_context`, before the terminal filter.
- `recall_summary` keeps the block with its marks in the compact reply, `recall_fit` puts it into the reply that it has cut, and `read_next_action` gains one state.
- The hook that prints a recall into a session prints the lines.
- The engine gains the same part in `native/read-engine/src/recall/lines.rs`. Until it exists there, an activation with the setting on is served by Python.
- No tool argument and no stored format changes.
- Out of scope: which pages a recall names, a search for lines across the whole memory, a shorter status, and leaving out lines that an earlier turn gave.
