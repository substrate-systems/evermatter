# Give a recall room for what it found

## Why

A recall found rows, rules in force and skills, and then cut them to keep a fixed small size. The reply named what it had cut and told the agent to ask again with a larger `max_chars`. That cost a second call, and the largest size was 8,000 characters, which can be too small for all of it. At a size with no room for an answer the recall was refused.

## What Changes

- A connector reply may take 20,000 characters. That is the default and the ceiling, and a caller may ask for less.
- No recall is refused for its size. Notices and the status shorten first, and then the reply grows until an answer fits.
- The leads are chosen for the same size as before, so the added room holds rows, rules, skills and the status, and no weaker leads.
- The command line, the API and the prompt hook keep their sizes.
- How many items of each list a reply shows first is set in `page-recall-lists`. Its shipped pages hold all fourteen rules and twelve skills of this change's test memories.

## Capabilities

### Modified Capabilities

- `context-activation`: the size of a connector reply, and what happens when it is too small.

## Impact

The `recall_context` tool, its schema and the packaged tool contract. A reply can cost more tokens. To undo, revert the commit: no data is written.
