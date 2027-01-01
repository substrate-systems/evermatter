## Context

This change makes no new decision. Its source is the design of `make-vault-store-canonical`, which moves under `openspec/changes/archive/` when that change archives:

- **D15, step 2** sets the seven conditions under which file mode retires and task 1.6 deletes the D9 modules.
- **D17** sets the rules for the removal of the in-vault collection replica (task 1.5).
- **Open Questions** hold the owner's decisions on durability and moved vaults, which task 1.5 waits for, and the Cloud cell projection question of task 1.2. This design carries two of them below.

## Goals / Non-Goals

**Goals**
- Retire file mode under the conditions of D15 step 2.
- Ship public Stage 2 retrieval only behind the gates of section 2 of the tasks.

**Non-Goals**
- No change to D15 step 1, its gates or its switch, which stay in `make-vault-store-canonical`.

## Decisions

### D1. The moved tasks keep their source's rules

Each moved task keeps the text and evidence that it had in `make-vault-store-canonical` and names its old number. The evidence lines of the Windows task stay under 6.3 there, and task 1.1 cites them. Where a task here and the source design disagree, the source design holds until a decision in this design amends it.

## Open Questions

Carried from the Open Questions of `make-vault-store-canonical`, where their evidence stays:

- Whether append-only pages such as `log.md` should become rows that the projection renders, so that a write appends one row instead of re-indexing a large page. Measure the transaction with and without that file first.
- Whether recall keeps the one-hop graph lane before task 2.1 or the outcome evaluation shows a gain.
