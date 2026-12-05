## Why

Two entity-page writes lose links or work today, and a busy save loses its refusal.

- `create_entity` takes no review, so it refuses the whole creation when it would add an edge that the relation barrier refuses: a bare `connections` entry to another entity page, a generic relation, or a weak relation such as `knows`. The agent loses the entity, not only the edge. Saving the entity, leaving the refused edge out and naming it in the response keeps the work and the rule.
- A page that changes kind across folders, such as a profile note that should be a person entity, has no single operation. The documented path is to create the page in the new folder and retire the old one. The new page gets a new identity, and every stored link to the old page keeps pointing at the retired path.

## The trade on typed links

The vault's rule is that every relation between two entities is typed, on every write path. Today `create_entity` enforces it by refusing. The agent must name the relation while it holds the evidence, or lose the entity. After this change the vault guarantee is the same: no untyped, generic or unreviewed weak edge between two entities is stored. But the agent now chooses whether to add the relation in a second call. An agent that skips that call leaves the two pages unlinked.

The change ships only if a real-model comparison shows that the trade does not cost typed edges (task 3.2). It runs the same cases through two arms, today's refusal and the new leave-out, with up to three repeats each. The score is whether the entity and the typed edge both exist at the end of the agent's turn. A case where the evidence states no relation succeeds when no edge is invented. If the leave-out arm ends with fewer typed edges, or invents one, the create half does not ship. The move half ships on its own.

## What Changes

- **Entity creation leaves out a refused edge.** `create_entity` creates the entity and leaves out every edge the barrier would refuse for a writer without review: a bare entity connection, a generic relation and a weak relation. One rule covers all three, so the agent's next likely call does not fail the same way. The response's `user_summary` says that the entity was saved without its link to each named target. Its `next_action` names the `edit_note` call that adds the relation to the new page, with the ranked relation options and the owner-page rule that the barrier's refusal carries today. For a weak relation it names the preview-then-review route that such an edit needs. A preview (`validate_only`) and a curation plan's create-entity step show the same left-out edges.
- **A page changes kind in one move.** `files.move` takes `fields`: the frontmatter values that change with the move.
  - The new kind decides the destination. An entity goes to the folder of its `entity_type`, as `create_entity` places it; a compiled note goes to its Notes folder. A `new_path` in another folder is refused.
  - The move runs the new kind's writer checks on the moved page. For an entity these are the registered type, declared facets, and the name checks (`ENTITY_EXISTS`, `ENTITY_AMBIGUOUS` and the identity decision).
  - `fields` sets frontmatter keys, and a null value removes one. Each key passes the checks that `edit_note` applies to the same key: system-owned keys (`exomem_id`, `moved_from`, `created`, `updated`) and schema-excluded keys are refused, governed values are validated, and an alias that another page already claims is refused. A key the new kind does not declare is kept and named in the response: no registry declares every key a page may carry, and dropping one would delete the user's data.
  - The page keeps its identity and its body. The move does not rewrite headings. An entity reads its summary from the first paragraph when it has no `## Summary`.
  - Every stored link to the page is rewritten, as in any move, and rolls back with it.
  - The page's own relations are judged under the new kind. A relation the new kind's scope refuses stops the move, and the refusal names the relation and the edit that fixes it first. An inbound link that the new kind turns into debt (a plain link that now joins two entities, or a relation whose scope excludes the new kind) is not refused, because it belongs to another page. The response names each such page and relation as debt.
  - The lineage entry records each key the move set or removed, with its prior value, so a move back restores the page. A curation plan's move step and its inverse carry `fields`, and the move preview's digest covers them.
  - It works the same in file mode and store mode.
  - A preview refuses every move its commit refuses.
- **A busy save hears about an untyped link at once.** When the service is busy, a `create_note` or `edit_note` is queued and the caller hears "accepted"; one that adds a plain link or generic relation to a page that exists then failed at replay, where the caller never saw it. Before such a save queues, the intake now refuses it with the commit's code and options. It judges only from a warm corpus and link resolver, within the declared check's budget, and leaves the save to its replay when a target does not resolve or a save queued or in flight ahead may set a page's frontmatter. A supersede queued ahead is not counted: in that rare race the call is refused, and a resend after the supersede commits is judged against the retired page.
- **The remediation** for a page whose kind does not fit its folder names `files.move` with `fields`, instead of create-then-retire.

## Deferred

- A delete with `force_orphan` still leaves stored links pointing at the deleted path. A later change can offer to repoint them.

## Impact

- Code: `link.py` (entity creation), `move_file.py`, `semantic_writes.py` and `semantic_contract.py` (move preflight with changed fields, remediation text), `curation.py` (create-entity and move steps), the `manage_memory` `files.move` argument schema and its generated docs, the `create_entity` docstring in `commands.py`.
- Skill scaffold: `references/mutation-results.md` "Relations on a write" describes the left-out edge and the retype move.
- Specs: `markdown-relations` (bare connections; entity creation's typed relations, split in two), `semantic-write-contract` (new requirements), `command-surface` (new lineage requirement), `relation-vocabulary-evolution` (writers without review; the plain-link scenario between two people now covers edits). `busy-write-intake` (a busy save's untyped link to an existing page is refused before queueing).
- Stored data: a kind-changing move's lineage entry carries the prior values of the keys it changed. No existing page is rewritten.
