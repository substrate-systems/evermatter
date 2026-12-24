# Proposal

## Why

A recall names the right page more often than it gives the answer. The reply holds titles, links and short descriptions, and the line that answers the request stands further down on the named page.

An agent that opens the page finds it. A fresh agent with the page in reach did so in the small tests. In real use an agent often makes no further call after a recall, and then the reply is all that it has. This change is for those recalls. For an agent that does open pages it must do no harm.

The default reply is cut to the size that the client asks for, so there is little room. A small test gave agents only the best word matches of the named pages, without any other reply and without a way to open a page. More answers were right than from the whole reply, and more were wrong too, because a part of a fact misled some of them. What the lines do inside a reply of the real size is not known yet. The first task answers that, before anything is built.

## What Changes

- **A lead can hold lines of its page.** A lead of the task context or an item of the turn slice gets the field `lines`: the lines of that page that share the rarest words with the request, and the number of lines that are not shown.
- **A line is a whole list item, paragraph or table row.** One of more than 60 words is cut between sentences and marked. A replaced, expired, disputed or overdue statement says so on its line.
- **The cut to size stays as it is, and the lines come after it.** They take the room that is left, then the room of the descriptions and links in the same two lists. No page leaves the reply and none is added. Rules, rows, positions, limits, skills, the agenda and the next step stay as they are.
- **It ships off.** One setting switches the lines on, for both engines.

## Capabilities

### Modified Capabilities

- `context-activation`: a lead can hold fitting lines of its page, and a cut reply makes room for them inside its two lists of pages.

## Impact

- `src/evermatter/page_lines.py` (new) picks the lines. `commands.op_activate_context` puts them on the leads before the terminal filter.
- `context_task` and the turn slice recheck them with the page that they came from.
- `recall_summary` keeps the marks of a line in the compact reply, and `recall_fit` puts the lines into the reply that it has cut.
- The engine gains the same part. Until it has it, Python serves an activation with the setting on.
- No tool argument and no stored format changes.
- Out of scope: which pages a recall names, pages of recorded positions, the text that the session hook prints, a search for lines across the whole memory, and leaving out lines that an earlier turn gave.
