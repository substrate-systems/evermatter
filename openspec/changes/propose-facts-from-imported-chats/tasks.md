## 1. The key, before any product code

- [ ] 1.1 Write the invented export (20 chats plus 4 older ones) and the key under `benchmarks/import_guidance/`, with every trap in the design's proof table in its own chat. Commit both before task 2. Verify: the export files through the real parser, and each key row names a chat that exists.

## 2. The queue and the marks

- [ ] 2.1 Add the pack-only attribute `conversation` to the source-kinds registry and set it on `session`. Verify: the registry loads it, an overlay cannot set it, and no code names the kind's key.
- [ ] 2.2 Emit the `imported_chat` family in the existing Source pass, newest first, and leave those Sources out of `unprocessed_source`. Register it for decisions and notices, outside the default set and the due block. Verify: the listing scenarios, custody precedence, and removal of the attribute makes the tests fail.
- [ ] 2.3 Add `imported_chats` to the queues of `list_review_items`, with compact rows, `user_summary`, `next_action`, the dropped lines and the short rules for a client without skills. Verify: no row holds chat text; a restricted caller gets no dropped lines; a cut listing says `unknown`. Measure one listing on 5,000 generated chats against the request budget, in the cloud.
- [ ] 2.4 Accept a list of `imported_chat` items in `decide_review_item`, by id, page or exact title, as one state write that reads only this family. Keep the list of saves as it is. Verify: all or nothing, a shared title, a mixed list refused, and no quiet offer armed.
- [ ] 2.5 Hide a chat whose file name in `imported_from` equals that of a left-out chat. Verify: a re-export with new messages stays hidden, and a chat that was only read appears again.
- [ ] 2.6 Check that a line's context can link its chat, that the link survives an edit, and that it does not count in the served profile's characters. If it cannot, save each line with `add_observation` and its `links`, and change the reference text to say so.

## 3. The offer

- [ ] 3.1 Record at the end of filing how many chats the stage derived, and add the next action to the finished reply and the filing view unless the notice is `quiet` or `off`. Verify: an import with chats, one without, and one after a no.

## 4. Skill text

- [ ] 4.1 After the change that shows existing profile lines has merged, write `references/imported-chats.md`: the flow, the table of what qualifies, where a kept line goes and the three marks. Keep it generic and under 90 lines.
- [ ] 4.2 Add one pointer each to `importing.md`, `profiles.md`, `tools.md` and the ingest workflow, and add "what do my old chats say about me" to the ingest description. Regenerate the plugin copies and derived documents. Verify: the shipped-calls check and the no-leak test pass.

## 5. Proof on the invented export

- [ ] 5.1 Add the four scenarios to the import guidance probe. Look up the price, state the expected total and stop at 3 dollars.
- [ ] 5.2 Run each scenario once on two models and grade against the key. Verify: the pass bars in the design. For a failure, change the reply or the text, and rerun that scenario only.

## 6. Trial and release

- [ ] 6.1 Run the trial that the design describes, on an owner's own export in a separate copy, from a build of this branch. Remove the conversations that the owner names before the import. Record only pass or fail here.
- [ ] 6.2 Delete the copy: vault, state folder, export, logs and session record. Verify that each is gone.
- [ ] 6.3 After the owner accepts the trial, add the user note, merge and release. Suggested note, title "Your old chats can introduce you": After you import your chats, your assistant can read the newest ones and suggest short facts about you. You choose which ones it keeps.
- [ ] 6.4 Synchronize the specs and archive this change.
