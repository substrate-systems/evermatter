## Context

The capture rules have a sentence on corrected claims. Agents read it as a rule about notes. A Records row needs `edit_record` and a source, and the rules name neither.

## Decisions

### 1. One sentence in the rules, no detector

Only the model that read both texts can judge that a row is out of date. A detector over words would guess.

### 2. The sentence says what not to do

Without "do not search for one", an agent that already holds every row reads page after page for a newer note.

### 3. The activation block carries it in `rules`

An older installed hook renders the `say` field within a fixed length. A longer `say` would be cut there. The `rules` field has its own limit.

The hook drops the entire field past that limit. Shorten the planning instructions to fit the combined rules.
Keep the instructions for bookings, plan creation, dates, deadlines, inbox items, waiting and changes of state.
The earlier replay tested the correction sentence with the earlier planning text.

## Risks / Trade-offs

- **A wrong correction.** The agent cites its source in `why`, the row keeps its history, and the person can restore it.
- **More text on every request.** One sentence, inside the present limits.

## Proof plan

One replay case on real models, with and without the sentence: a newer note shows that two rows are out of date, and the person asks about them. The rows must be corrected, each with the note as its source.
