# Give a recall room for what it found

## Why

A recall found rows, rules in force and skills, and then cut them to keep a fixed small size. The agent answered without them and did not know that they were there. At a small size the recall was refused.

## What Changes

- A connector reply may take 20,000 characters. That is the default and the ceiling, and a caller may ask for less.
- No recall is refused for its size. Notices and the status shorten first, and then the reply grows until an answer fits.
- The leads are chosen for the same size as before, so the added room holds rows, rules, skills and the status, and no weaker leads.
- The command line, the API and the prompt hook keep their sizes.

## Capabilities

### Modified Capabilities

- `context-activation`: the size of a connector reply, and what happens when it is too small.

## Impact

The `recall_context` tool, its schema and the packaged tool contract. A reply can cost more tokens. To undo, revert the commit: no data is written.
