# Tasks

Start after `capture-structured-work-automatically` merges. Merge after the compiled engine saves its first kind of row, together with the port in section 11. This change builds on its automatic create, `new_fields` and incident-suite harness.

## 1. The restructure leaf

- [x] 1.1 Add `restructure` to `change_records` and `change_plans` with the closed step set, `preview`, `undo` and an `origin` that may be `declined`. Implement it once in the collection substrate, on the store (`collection_store/writer.py`) and on file-only collections (`records.py`). File-only identity moves are 1.7, and a split on an enrolled store is 1.8.
- [x] 1.2 Before commit, apply the steps, apply their inverse, and compare with the prior manifest and rows. Refuse naming the step and rows on any difference. Validate every dependent and refuse naming it.
- [x] 1.3 Record the inverse steps, moved-row origins and folded-row prior versions. Make `undo` run the same check and write its own history entry.
- [x] 1.4 Refuse a restructure or an undo that writes and retracts more than 256 rows together, a moved row counting twice, or that reaches a collection of more than 4,000 current rows, with `RESTRUCTURE_TOO_MANY_ROWS`, naming the count and a way forward, and changing nothing. A store collection counts its rows in SQL before it loads one. A step that brings something back and an undo that touches no row are exempt from the second limit. A resumable job for larger restructures is a follow-up change (design decision 8).
- [x] 1.5 Decide whether the restructure's history event needs a new reader floor. Decided: store schema 26 adds the shape-history table, and an older release refuses a schema-26 store as newer than it supports, as for every earlier store schema. No upgrade-barrier entry is added; no store schema bump has one. The CI pin of the release one schema back names the last published release that reads schema 25.
- [x] 1.6 Test each step and its undo on a store collection, and each step but the identity moves of 1.7 on a file-only collection. Add one test each for a lossy retype, a conflicting merge, an undo that later rows make lossy, and a broken saved view.
- [x] 1.7 File-only identity moves are not built; they refuse `RESTRUCTURE_MOVE_UNAVAILABLE` in one place. Markdown-only collections are retired by a follow-up change that enrols new vaults in the store and migrates existing collections.
- [x] 1.8 Admit a split's new collection on a store that an ownership marker enrols, so `split_out` stops refusing `RESTRUCTURE_MOVE_UNAVAILABLE` there. The admitted create publishes the marker after its commit, so the split's moves and that admission need one recoverable order.

## 2. Retirement

- [x] 2.1 Implement `retire`, `restore`, `retire_field` and `restore_field`. Keep every row, value and history entry.
- [x] 2.2 Remove retired collections from `search_memory`, `recall_context`, the Records routing advisory, `collection_candidate` and the default inventory through one flag, the manifest's `lifecycle`, which each surface reads once per manifest. Report the retired count; list them on request with `include_retired`.
- [x] 2.3 Answer a read by identity, marked retired, with the successor. Refuse a new row with a pointer to the successor or `restore`. Refuse `add_record` `new_collection` on a retired title.
- [x] 2.4 Test that a retired collection leaves search and stays readable, that restore returns it, and that a retired field keeps its values.

## 3. Automatic bounds and shape history

- [x] 3.1 Add `automatic: true` to `restructure`. Check the bounds in `automatic_collection.py`, beside the creation bounds, reusing `MAX_FIELDS`. Refuse `AUTOMATIC_RESTRUCTURE_REFUSED` naming the bound and the plain-words way forward.
- [x] 3.2 Write one shape-history entry per create, restructure, undo and `new_fields` addition, with its origin. Count the per-collection daily bound from that history, excluding undos and field additions.
- [x] 3.3 Show the 5 newest entries and the total per collection in the Records and Planning inventories. Page the full history through `inspect`.
- [x] 3.4 Test each refused bound once, a committed automatic restructure on each storage mode, an exempt undo, and the inventory's bounded history.

## 4. Planning

- [x] 4.1 Refuse field steps on Planning core fields.
- [x] 4.2 Keep item identity in a merge or split, carry same-collection `parent` and `area` references on a merge, and refuse a split that separates an item from them. A merge's field mapping calls the core-field guard of 4.1; a split keeps every field, so it changes no core field.
- [x] 4.3 Test a refused core-field step on a file-only and a store Planning collection.
- [x] 4.4 Test a merge that keeps references resolvable and a refused orphaning split.

## 5. Envelope

- [x] 5.1 In `src/evermatter/envelope.py`, serve a bounded automatic restructure under `proactive_capture` and keep the rest, and every permanent deletion, under `restructure_execution`. Update the served texts that say schema changes and merges stay confirm-required.
- [x] 5.2 Update the envelope tests that pin the old split.

## 6. What reaches the user

- [x] 6.1 In `mutation_terminal.py`, name a Records or Planning row by its label and its collection by its title in `user_summary`, for file-backed and SQLite-backed writes. Release the label only under the existing title check. Keep the stored terminal unchanged.
- [x] 6.2 Define the restructure summary per step kind once, beside the step definitions. Give renames, retypes and rekeys no `user_summary`.
- [x] 6.3 Extend `NARRATION_RULE` with the plain-words and no-mention sentences. Measure the compact bootstrap ceiling before and after, and trim to fit without raising it.
- [x] 6.4 Replace "name the collection and the rows" in the served Records procedure with "report what you kept, in the user's words". Teach the restructure, the surface-or-silent rule, the one-question rule and explicit design. Cover the scaffold (`SKILL.md`, `references/planning-records.md`, `references/operations.md`), the bootstrap Records teaching in `commands.py`, and the `add_record` and `change_records` descriptions in `operation_entries.py`.
- [x] 6.5 In `_hooks/evermatter_capture_nudge.py`, drop the `Saved ->` reply match and count a save from the tool result alone. Replay the recorded reminder corpus through the old and the new hook with `python -m membench.outcome.incidents.reminder_replay` and compare the reminder rate. Applied: with the transcript readable, as in an interactive session, the two hooks remind alike. Without one, this change's hook reminds after a save that it cannot see, so the harness keeps a hooked session's transcript.
- [x] 6.6 Test that a row append's `user_summary` holds no path on each storage mode. Test that a withheld key names the collection alone, and that a rekey has no summary.
- [x] 6.7 Regenerate the skill-contract stamps, the plugin skills, the cloud plugin bundles and the tool-surface fingerprint. Run each generator's own check.
- [x] 6.8 Carry the reshape on the surfaces a session reads without bootstrap (design decision 4): a reshape clause in the per-turn capture rules within the hook's 1,000-character cap, `reshape_route` on the Records and Planning inventory, the rekey remedy on an `add_record` whose derived key a stored row holds, and `origin: user_design` on `new_collection`. Name an Entity merge in the instruction blocks' confirmed merge rule. Applied: `restructure.RESHAPE_CUE` closes `prominence._CAPTURE_RULES` 5 characters under the cap; `record_governance` returns `reshape_route` on the inventory; `record_memory._KEY_TAKEN_REMEDY` names the rekey step; `new_collection` describes `origin: user_design`; the instruction blocks in `docs/prominence.md` keep confirmation for "Entity merge or page curation".
- [x] 6.9 Keep a further occurrence in one save: `occurrence_by` on `add_record` (design decision 4a), with tests for the taken key, the free key, a replay, the same date, a key that cannot change, and advisory capture.

## 7. Latency proof

- [x] 7.1 Measure the hold of a restructure at the 256-row bound for each step kind and its undo, on an enrolled store through the service and on a store without a marker, with three repeats. Each hold stays at most 0.5 s. The collection bound comes from `scripts/measure-restructure-hold.py ROWS --repeats 3`, which times retitle, add field, rename, retype, split, merge and rekey, each with its undo. The bound is 4,000 current rows, which leaves room for the longer hold of a call through the service.

- [x] 7.2 Hand every read of the read door's four commands to the service while a collection in the store is retired, with one test for each way to read, on a fixture that a later port of retirement to the engine can reuse.
- [x] 7.3 Carry an added field's whole declaration through the add, its undo, its retirement and its restoration, and send `new_fields` with a unit or a reference through the same step.
- [x] 7.4 Write an entry on the other collection of a merge or a split, with the user's decisions that travel with the rows, and count it there. Refuse an automatic step that puts away, retitles or sets aside what the user made or approved.
- [x] 7.5 Let an undo that touches no row, and a step that brings something back, run at any size. Refuse a merge's undo while its target is retired, an undo whose field name now stands for another field, and a merge of a field in use with one set aside. Close the read door for a retired field.

## 8. Acceptance on real models

- [x] 8.1 Add the `restructure`, `rows_preserved` and `plain_reply` checks to `benchmarks/membench/outcome/incidents/`.
- [x] 8.2 Add the cases that design.md lists, in invented domains, for the hooked and the hookless actor.
- [ ] 8.3 Run the parent change's head against this change at one draw. Read every failure's trace and fix its cause. Run both heads at three draws for the comparison that the merge rests on, and hand over the passing cases at three draws. The definition of a counted question changed after results were seen, so judge every kept reply of both heads again under the final text, passes included, and say so in each run record. State the hookless actor's cost before the paid run and record each paid run in the eval-runs collection.
- [x] 8.4 If replies still name internals once the reshape works (8.3), carry the plain-words sentence on the write receipt that the reply is composed from. The custom-instruction blocks and the per-turn capture rules have no room under their caps (design decision 6). Applied: the replies still named collections, fields, keys and rows, so every Records and Planning write reply carries `say` (`mutation_terminal.PLAIN_REPLY`), and the key-taken refusal ends with the same instruction.
- [x] 8.5 Remove the refusals that the real-model runs hit without need: a merge undo after a later row, a split's filter in the form of `query_records`, and a merge's entry id sent to the list that took the rows.

## 9. Refresh after capture-structured-work-automatically archives

Each item below MODIFIES a requirement that the parent change adds or rewrites. Until it archives, the canonical `delegation-envelope` still asks for a separate confirmation of a schema change. Write each delta after it archives, copying the then-canonical text and keeping every scenario.

- [ ] 9.1 `delegation-envelope` "Collection creation is bounded capture or confirmed restructuring": a bounded lossless restructure follows `proactive_capture`; drop schema changes, merges and migrations from its `restructure_execution` list and from its standing-delegation scenario.
- [ ] 9.2 `delegation-envelope` "Handing over an artifact does not bypass write authority": a schema change follows the restructure classification, not a separate confirmed `restructure_execution`.
- [ ] 9.3 `records` "Agents infer Records participation from observed state": report in the user's words, and keep a further occurrence as its own row instead of updating the row that the key names.
- [ ] 9.4 `records` "An automatic collection creation is bounded by the server": the inventory's automatic flag becomes the shape-history origin.
- [ ] 9.5 `records` "`add_record` creates a minimal collection for its first row": the receipt states the creation in plain words, a retired title is refused with a pointer to `restore`, and `origin: user_design` records a create whose details the user named, which no automatic-creation bound limits.
- [ ] 9.6 `agent-bootstrap-contract` "Bootstrap teaches Records routing and boundaries" and "The capture predicate covers stated intent and observed outcomes": report in the user's words, and teach the restructure and the one-question rule.
- [ ] 9.7 `records-release-acceptance` "Codex and Claude infer Records without prompt naming": the report names the user's things in their words.

## 10. Fold the receipt precedence

- [ ] 10.1 After `accelerate-durable-write-acknowledgement`, `return-minimal-agent-replies` and `replace-agent-tool-surface` archive, fold "A Records or Planning receipt names the user's things" into "Compact Success Is The Default Projection". Remove its precedence sentence.

## 11. Delivery

- [ ] 11.1 Run the scoped suites while building and the full corpus before review. Run the privacy gate.
- [ ] 11.2 Port to the compiled engine: accept the new store schema, hand back an append with `occurrence_by`, and hand back each write to a retired collection or to one with a retired field, each create and each `new_fields` addition that needs a shape-history entry. Test each with the engine's switches on, on the fixture of 7.2. Repeat the served hold of 7.1 with the engine saving beside it.
- [ ] 11.3 Deliver in one PR with an independent review. The change touches stored data, so one review pass applies unless the reviewer writes `Risk lens: yes`.
- [ ] 11.4 After release, run the acceptance check on the installed personal service from a fresh session.
- [ ] 11.5 Synchronise the deltas into the canonical specs and archive with `openspec archive`, validating before and after.

## Follow-ups (separate changes)

- Teach the read engine retirement of collections and fields, so that one retired list no longer sends every read to the service.
- Find a moved row, and its earlier versions, by the key or list that it left. It belongs with the declared links between rows.
- Three rare undo chains. None loses a row. A list that took rows, was split off, and came back after the undo of that split passes the check for a later merge. A restored list with a new row blocks the undo of its merge, and so of the one before. A restored list keeps the name of its old successor, so a later retirement points there instead of to `restore`.
- Graph restructuring: entity merge, split and retype, and relation retype, under the same principles. It builds on `promote-referents-without-nudges` and the curation compensation plan.
- Automatic creation of a Planning collection.
- Restructures of more than 256 rewritten rows, or of a collection of more than 4,000 rows, as a resumable job: reads serve the prior shape until publish, and writes to that collection refuse `COLLECTION_RESTRUCTURING` with a retry hint. It needs the store changes that design decision 8 names. A set-based publish of every new version and a move of the current-version pointers alone can each exceed the hold budget at the load target, so the publish must run in batches.
