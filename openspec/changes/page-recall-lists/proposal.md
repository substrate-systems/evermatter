# Page the lists of a recall

## Why

A recall cut each list at a fixed number of characters. The agent saw the start of a list, could not tell how much was left, and had no call that read the rest.

## What Changes

- Each list of a recall reply shows a first page in whole items.
- A list that goes on says how many items it has and how many are left. A ranked list says that more may match.
- Both carry a `more` value. Passed back to `recall_context`, alone, it returns the next page of that list and nothing else.
- `limit` sets the items of a page. The vault's owner sets the first page of each list in the activation conventions.
- When a reply still has to shrink, every list keeps a short page before any list goes.
- The prompt hook names the next page of each list that it prints only in part.

## Capabilities

### Modified Capabilities

- `context-activation`: the lists of a recall in pages.

## Impact

`recall_context` gets two optional arguments, so the tool contract changes and its committed size budget rises by 198 bytes. The owner can set ten new budgets. No data is written and the order of every list stays. To undo, revert the commit: a `more` value that a chat still holds is then an unknown argument.
