# Design

## Context

Two engines compile a recall, and a last step fits it to its size. The prompt hook prints a part of the packet on its own.

## Decisions

- **Pages are cut after the terminal filter, at the door.** Either engine then needs no change, and a page holds only what the filter let through for the caller who asks now.
- **`more` holds the question, not the answer.** It carries the list, the words and keys of the recall where the list depends on them, and a short digest of each item shown. It names no page and grants nothing. A page compiles the same recall again with room for that list. Nothing is stored on the server.
- **Words that are too long stay out.** A value is a part of each list, so it has a length limit. Above it, the caller sends the same turn and conversation beside `more`, and the refusal says so.
- **The digests stand last.** The hook prints fewer items than the packet has. It cuts the value behind the last item that it printed, with no knowledge of the rest of the format.
- **A next page is compiled by Python.** The engine's frame has no room for a whole list. A page is a rare call, so its time matters less than a second set of bounds in the engine.
- **`limit` serves both uses.** With `more` it is the size of that page, and with a turn the first page of every list. A size for each list by name would have cost schema room on every call, and `more` with `limit` does the same for one list.
- **First pages:** leads 5, map 8, skills 8, positions 10, matching lines 6, pages that the message reached 10, topic profiles and vocabularies 10, standing preferences 10, rules 12. Twenty rules with their dates and refs take half of the reply, which leaves too little for the other lists.
- **An owner's character bound still holds on the first page.** The counts show what it left out, and `more` reads past it. A bound of 0 keeps the list off.
- **The matching lines stop at six on a first page,** three of one page, so a higher setting changes nothing there. Their next pages have neither bound.
- **The leads end at twelve.** A recall chooses no more than that. The last page says that search looks further.

## Not paged here

- Each Records entry already says its total and names its own paged query.
- The agenda keeps its twelve rows on the first page and has `more` behind them.
- `related` pages and the sums of a collection have no page.
- A list that the caller holds is not sent again, and its first `more` value still reads on.

## Risks

- A `more` value costs about 100 to 900 characters for each list that goes on.
- A list can change between two pages. The reply then says `list_changed` and how to start again.
