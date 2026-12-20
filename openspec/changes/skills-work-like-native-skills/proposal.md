# Proposal

## Why

An owner can now create a skill on the fly with Evermatter's own tools, from any client: one `SKILL.md` page and its folder. Such a skill should behave like a skill the client installs itself. On a store-mode vault it does not yet do so, in three ways:

1. **A new, moved or deleted skill arrives late.** In store mode a governed write gets no derived receipt, so the background pass never folds the context catalogue. The catalogue moves only when a recall schedules a whole-vault fold in a background slot that drops jobs when busy. That recall is answered before the fold lands, so the change shows on a later recall at the earliest. The existing scenarios "An edited skill reaches the next turn" and "A new skill is listed without an install" do not hold in store mode.
2. **Some skills arrive as a name only.** The shipped bound, 3,500 characters, lists about 13 skills with full 200-character summaries. A vault with more skills gets the rest by name only.
3. **Two words for one thing.** Writers meet "procedure" and "skill" for a method that agents follow.

## What Changes

- **A skill write reaches the next recall in store mode.** After a store commit, the derivation step folds that commit's `SKILL.md` paths into the context catalogue: a write, both ends of a move, and a delete. It runs where the commit's other derived rows are written, so governed writes and watcher imports both get it. A failed fold is retried by the store thread. No managed store-mode recall request folds the catalogue.
- **The shipped catalogue bound rises to 8,000**, the top of its range. A vault of up to about 28 skills with full 200-character summaries is listed whole, and more when summaries are shorter. A skill's `when_to_use` line counts in the same bound, so a vault whose skills set a full-length one fits about half as many. Skills stay before collections, and whole items still fit or move to names.
- **One word for an agent method, with its guard.** The `procedure` note type's guidance (registry data) tells a writer to keep a method that agents follow as a skill. The scaffold teaches that an agent writes, changes, moves or deletes a skill only when the person asks for it in their own turn, because a skill is followed without an approval step. Approval keeps its name and mechanics for procedures.

No model call, ranker or threshold is added. A per-turn block that points at skills by search missed its bar when measured (design, D4).

## Capabilities

### Modified Capabilities

- `vault-skills`: the catalogue's default bound; new requirements "A skill write reaches the next recall in store mode" and "An agent writes a skill only at the person's ask".

## Impact

Code: `vault_store/derivation.py` (the fold inside a derived batch), `context_catalogue.py` (a bounded path fold), `_scaffold/_Schema/activation-conventions.yaml` (the default), `vocabulary/packs/core/note-types.yaml` (the `procedure` guidance, data only), the skill scaffold text and its regenerated plugin copies.

Undo: revert the change. It migrates no stored data. The rows that the fold writes are the rows that the whole-vault fold writes.
