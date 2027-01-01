## Why

Recall reads a message by meaning only at its start, about the first 40 tokens. A person who pastes a log or tells a story first and asks at the end has the question matched by its words alone. An earlier message that travels with the turn loses its end in the same way: it is cut at a fixed size that keeps its start.

The start alone was read for one reason: an encoding costs time in proportion to its length, and a recall answers within a fixed time. A bound must stay, but it need not fall on the question.

## What Changes

- A message longer than one reading is read in a fixed number of pieces at most: its end first, then its start, then backwards from the end.
- Each piece keeps its own best finds, and the finds are taken in turn. A pasted log cannot take every place.
- The rarest words of the whole message come first in the word search, and the last piece keeps a few places for its own. A name in the last piece keeps its place beside the names above it.
- The client's `conversation.focus` is one of the readings.
- When part of the message was not read by meaning, the reply says so.
- An earlier message over its bound keeps both its ends, in the server and in the hook.
- A message that fits one reading is read as before.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `context-activation`: how a long message is read by meaning and by its words.
- `conversation-aware-activation`: which part of an earlier message is kept.

## Impact

`turn_pieces.py` (new), `embeddings.py`, `lexstore.py`, `working_set.py`, `working_set_runtime.py`, `working_set_resolve.py`, `working_set_conversation.py`, `context_views.py`, `recall_summary.py`, `recall_fit.py`, and the retrieve hook with its copies. The native read engine reads one text, so it leaves a long message to Python until it reads the pieces too. No stored data, schema version or tool parameter changes.
