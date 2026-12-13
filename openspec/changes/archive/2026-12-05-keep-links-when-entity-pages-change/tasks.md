## 1. Entity creation leaves out a refused edge

- [x] 1.1 `create_entity` creates the entity and leaves out every edge the barrier refuses for a writer without review: a bare entity connection, a generic relation and a weak relation.
- [x] 1.2 Its `user_summary` names each left-out target; its `next_action` names the `edit_note` call with the ranked options and the owner-page rule, and the preview-then-review route for a weak relation.
- [x] 1.3 A preview (`validate_only`) and a curation plan's create-entity step show the same left-out edges.
- [x] 1.4 Update the `create_entity` docstring and the scaffold's `references/mutation-results.md` "Relations on a write".
- [x] 1.5 Tests: a bare person-to-person connection, a generic relation and a `knows` relation each leave the entity saved without the edge, with the summary and next action; a preview writes nothing and names the edge. Update the existing tests that assert the whole-creation refusal for a weak or plain entity edge.

## 2. A page changes kind in one move

- [x] 2.1 `files.move` takes `fields`; the new kind decides the destination folder and a `new_path` elsewhere is refused.
- [x] 2.2 The move runs the new kind's writer checks (for an entity: registered type, facets, name checks) on the moved page.
- [x] 2.3 `fields` sets keys, removes a key set to null, refuses identity and lineage keys, and keeps and names a key the new kind does not declare.
- [x] 2.4 The page's relations are judged under the new kind; an inbound link the new kind turns into debt is named with its page, not refused.
- [x] 2.5 The page keeps identity and body; stored links are rewritten and roll back as in any move.
- [x] 2.6 The lineage entry records each key set or removed with its prior value; a move back restores the page; a curation plan's move step and inverse carry `fields`; the preview digest covers `fields`; file mode and store mode agree.
- [x] 2.7 The preview refuses what the commit refuses; the kind-folder remediation names `files.move` with `fields`.
- [x] 2.8 Tests: one per scenario in the semantic-write-contract and command-surface deltas.

## 3. Proof and delivery

- [x] 3.1 Regenerate the tool schema docs, skill copies and plugin artifacts that carry the changed arguments and text.
- [x] 3.2 Real-model comparison for the create half: the same cases through the refusal arm and the leave-out arm, up to three repeats each. Score: entity and typed edge both exist at the end of the turn; on a case whose evidence states no relation, success is no invented edge. Ship the create half only if the leave-out arm keeps as many typed edges and invents none. Record the run in the eval-runs collection.
- [x] 3.3 Real-model check for the move half, one draw: an agent told to file a profile note as a person uses one `files.move` with `fields`.

## 4. A busy save's untyped link is refused at call time

- [x] 4.1 Before a `create_note` or `edit_note` save queues, refuse a plain link or generic relation it adds whose target resolves, with the commit's code and options; leave a forward link, a cold corpus or resolver, or a spent budget to the replay.
- [x] 4.2 The check runs only from a warm link resolver as well as a resident corpus.
- [x] 4.3 The check leaves the save queued when an open or in-flight save that sets frontmatter fields (any page) is held, with a test. No per-path queue query stays flat as the queue grows, so the check reads the declaration mark, as the declared value check does.
- [x] 4.4 A test shows that a slow preview leaves the save queued within the declared check's budget.
- [x] 4.5 The canonical requirement "A save its arguments condemn is refused, not queued" names the untyped-link refusal as a second exception.
