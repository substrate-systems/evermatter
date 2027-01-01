# Proposal

## Why

A recall reply has a small fixed default size and a size below which it is refused. Rows, positions or standing lines that answer the turn are then left out, or the person gets nothing at all, although every client carries a much longer tool reply.

## What Changes

- **A recall is not refused for lack of room.** It answers with what the turn needs first, and says what it left out. Notices on earlier saves shorten, and go, before a found thing does.
- **The default and the ceiling are 20,000 characters, as a safety net.** A reply is meant to be shorter, by what it holds.
- **General lists still give way above 6,000** when a caller names no size, so an ordinary reply does not grow to the safety net. Rows, positions, standing lines, rules in force, what falls due, choices and the first three leads grow beyond it.
- **A caller that names a size keeps it**, where an answer fits it.
- **Rows and rules in force are bounded by their counts.** The shipped `records_max_chars` and `standing_rules_max_chars` become 8,000 for a reply that the connector cuts afterwards. The prompt hook, the REST door, the command line and a full reply keep 2,000 and 2,400. The bound on positions stays: one page can hold dozens that the turn does not need.

## Impact

- `recall_fit`, `command_surface`, `commands`, the shipped activation conventions, and the read engine's argument parsing.
- A recall can be longer than before. The proof compares old and new replies on the same cases: right answers, unrelated material, time and size.
