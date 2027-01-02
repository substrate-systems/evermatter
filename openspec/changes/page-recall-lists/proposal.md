# Page the lists of a recall

## Why

A recall cut each list at a fixed number of characters. The reply named the lists that it had cut, and told the agent to ask again with a larger `max_chars` or to search. A larger reply repeats everything, has a ceiling, and can still cut the same list. No call read only the rest of one list, and only some lists said how many items were left.

## What Changes

- Each list of a recall reply shows a first page in whole items. The shipped pages hold back nothing that an ordinary reply showed before: twenty items, six for the matching lines, and for the map and the skills all that the recall chose. Only a reply over its size, or a page size that the caller or the owner sets, shows fewer.
- A list that goes on says how many items it has and how many are left. A ranked list says that more may match.
- Both carry a `more` value. Passed back to `recall_context` it returns the next page of that list and nothing else. It needs nothing beside it, unless the request was very long: then the caller sends the same turn and conversation with it.
- `limit` sets the items of a page. The vault's owner sets the first page of each list in the activation conventions.
- When a reply has to shrink, the other lists shorten to three items before the rows and the skills do, and before any list goes. So a caller who asks for a small size can see fewer leads at once than before, with `more` for the rest.
- The prompt hook names the next page of each list that it prints only in part.
- The API, the command line and full detail return their lists as before, and carry the `more` value of each list in a new field, `paging`.

## The closest existing option

`ranked_paging.py` pages a ranked search. Its value holds digests of the search's hits and a place in one deep ranking, and the caller repeats the query. A recall has eleven lists, most of them with a true end and no ranking, and the prompt hook must be able to hand over a value that works without the message. So its format could not serve. Its ideas do: digests of what was shown, `more_may_match` and `list_changed`.

`search_memory` calls its argument `continuation`, and so names the field that it returns. A recall returns one value for each list, inside the list, as `more`, and the argument has the name of the field that it is copied from. The name `continuation` would also stand beside this tool's `continuity`, which is another thing.

## Not proven

No test has yet shown that a real model reads a next page. That is checked after the release, and the change is not archived before it.

## Capabilities

### Modified Capabilities

- `context-activation`: the lists of a recall in pages.

## Impact

`recall_context` gets two optional arguments, so the tool contract changes and its committed size budget rises by 198 bytes. The owner can set ten new budgets. No data is written and the order of every list stays. To undo, revert the commit: a `more` value that a chat still holds is then an unknown argument.
