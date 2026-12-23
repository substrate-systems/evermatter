## Why

A person asks for advice on painting the shed, and memory holds a page about the shed. The reply opens with "Memory found 12 leads for this message, including" three coding sessions. The shed page stands further down as a bare title.

Two causes. The first line lists the task-context candidates before the turn slice, and a page in the slice is never a candidate as well, so three candidates are enough to hide it. And a page whose list stands right under its heading has no description, because the lede skips a block that starts with a heading.

## What Changes

- `user_summary` names the turn slice's pages before the candidates. When the slice alone would fill the three places, the last one goes to the first candidate.
- The `task_read` step says to open a ref from the turn slice first, only while the reply holds a slice item.
- A page's stored description is taken from its prose without headings, unit metadata rows, and the lines and sections of the categories that the registry gives to the contact intent. A phone number therefore no longer describes a person's page.
- Every description is made again once after the update, and again when those categories change: in the background, in batches that survive a stop. The stored rows keep serving until then, and a change to the vault waits for one small batch at most.

## Capabilities

### Modified Capabilities

- `context-activation`: what a recall reply names first, and what a page's description is made of.

## Impact

`recall_summary`, `read_next_action`, `context_catalogue`, the new `page_description`, and the retrieve hook's generated copy of the step. No ranking, matching text, schema version or parser version changes.
