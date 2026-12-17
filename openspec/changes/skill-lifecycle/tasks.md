## 1. Creation through the note writer

- [x] 1.1 Add the pack-only `skill_folder` note-type attribute, the `note_types.agent_skill` predicate and the core pack's `skill` type with guidance that sets it apart from `procedure`.
- [x] 1.2 Route `create_note` for such a type to `skill_notes.create`, which writes `<skill_folder>/<name>/SKILL.md` through `create_file` with the summary as description and states its own reply.
- [x] 1.3 Name the skill routes in the wire refusal and the fields-bag refusal of a note writer that receives `name` or `description`, built from the registry entry.
- [x] 1.4 Name skills in the `create_note` and `manage_memory` descriptions, raise the schema budget with a dated note, and regenerate the tool-surface contract.

## 2. Ids for skill pages

- [x] 2.1 Give `SKILL.md` pages and markdown in a skill's folder an id in `files.create`.
- [x] 2.2 Give such a page an id on a governed edit when it has none.

## 3. Invocation modes

- [x] 3.1 Read the invocation keys into a mode, store the key mode and `when_to_use` in the context catalogue, and migrate existing rows.
- [x] 3.2 Enforce the mode in the recall listing, the method selection, the skills extension and the skill block, and serve `when` in the listing bound and the hook's listing line.
- [x] 3.3 Refuse a write that sets an invocation key of the wrong type, at create and at edit, naming the fix.
- [x] 3.4 Leave a disabled skill's text out of the agent's read unless the read sets `for_edit`, and keep edit and revert working.

## 4. Revert

- [x] 4.1 Add `edit_note` `revert` with `revision`, restoring the page before a recorded revision through the governed edit path, with a preview.

## 5. Proof and delivery

- [x] 5.1 Cover each mode, the ids, the key refusals, revert, the `skill` type and the refusal route with in-process tests through the public tools.
- [x] 5.2 Add the recall flag for skills that a recall served without confirming them (a wait abandoned, a cold start or a failed fold), after the store-mode skill fold merges, with the description-edit test it leaves open.
  Evidence: a file-mode skill write folds its pages after commit (`context_catalogue.fold_written_skills`, called from `vault._batch_atomic_write_locked` and `reserved_paths.move_generic_path`); the skills block's `behind` state and `note` come from `skills_context.compile_listing(behind=...)` and `skills_context.behind_block`. `tests/test_skill_propagation.py` covers create, description edit, explicit-only key, move and delete in a managed file-mode vault, the store-mode description edit, a forced fold failure, a store-mode request that stops waiting, and a cold start; its five file-mode tests fail with the write-path fold switched off.
- [ ] 5.3 Run the skills acceptance journey on both actors: it fails on the baseline at creation and propagation and passes pass^3 on the branch.
- [ ] 5.4 Synchronize this delta into `openspec/specs/vault-skills/spec.md` and archive the change after merge.
