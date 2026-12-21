## 1. Spec and text

- [x] 1.1 Make `save_source` keep `domain` (placement and `find_types` read it) and also write the domain key into the page's `topics` (the settings read it through `vocabulary_topics.page_domain_origins`), with a code comment at the write that says why both stay.
- [x] 1.2 Reword the supersession reference in `src/evermatter/_scaffold/_Schema/references/supersession.md`: a replaced decision, rule or plan is superseded, a refuted claim keeps its verdict.
- [x] 1.3 Add the file-row step (find the collection with `query_records` and add the row in the same turn, for `save_evidence` and `save_source` alike; the server suggests none), the named-venue event step and the preview-a-standing-choice step to `src/evermatter/_scaffold/_Schema/workflow-skills/evermatter-capture/SKILL.md` and `src/evermatter/_scaffold/_Schema/SKILL.md`.
- [x] 1.4 Name standing choices, not conclusions, in the capture check text of `src/evermatter/_hooks/evermatter_capture_nudge.py`, within its byte ceiling.
- [x] 1.5 Regenerate the skill copies with `scripts/refresh-skill-contract.py` and `scripts/cloud-plugin.py`, and pass the generated-file checks.
- [x] 1.6 Add the user note under `user-notes/`.

## 2. Code

- [x] 2.1 Add `title` to `save_evidence` for a one-file call in `src/evermatter/public_tools.py` and `src/evermatter/commands.py`. Fall back to the first sentence of `description`, cut at a word boundary within the title limit, then to `Evidence: <file name>`. Several files keep their names.
- [x] 2.2 Store a marker on the sidecar that capture set the title, and make the media re-render pass the stored title to `_render_sidecar` in `src/evermatter/media_processing.py`.
- [x] 2.3 Add `domain` to `create_note` and `save_evidence`, resolved as `save_source` resolves it, and merge the key into the page's `topics`, never overwriting the topics the caller sent. Leave the shared resolver unchanged: new keys register and a near miss warns, as today.
- [x] 2.4 Make the capture skill lead the agent to preview a standing choice and, when it replaces a candidate, to write it with `edit_note` `supersede_observation` on the earlier unit's page in place of a new unit. After a committed save's reply, it supersedes on the earlier page and the note keeps its copy. Where the page is not writable or the replacement is unsure, the agent names the candidate to the person. Add no argument and no relation to `links`.
- [x] 2.5 Return `possible_supersedes` (up to three in-force `standing` units on pages sharing a domain, project or topic, from the caller's admitted view only, ranked by recall's relevance score) from saves whose category carries `standing`, and from the `preview` of `create_note` and `add_observation` without writing. Return none for a save with no domain, project or topic. Compute the list at call time, before a busy-intake receipt is returned.

## 3. Tests

- [x] 3.1 In `tests/test_evidence_custody_default.py`, prove the title order for one file (`title`, first sentence of `description`, file name) and that several files keep their names.
- [x] 3.2 Prove that extraction keeps a title that the stored marker says capture set.
- [x] 3.3 In `tests/test_source_taxonomy.py`, prove that all three tools put the domain key in `topics` beside the caller's own topics, register a new key as today, and that a near miss warns naming the registered key and still saves.
- [x] 3.4 Prove that the `preview` of a standing save returns `possible_supersedes` and writes nothing.
- [x] 3.5 Prove that `possible_supersedes` appears only for the `standing` trait and holds at most three in-force units on a shared domain, project or topic, and never lists a unit on a page the caller may not read.

## 4. Real-model proof and installed checks

- [ ] 4.1 Proof budget: no metered spend; the runs use a subscription actor. Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch, each with a tool-argument oracle; admit each new case at three draws. A meal photo with a caption, in a vault with a meals collection that an agent created earlier: the Evidence page title says what it shows, and a row lands in that collection.
- [ ] 4.2 Same runner and arms: a newer decision on a subject with an older one in force on another page of the same domain has the agent preview, then supersede the older unit on its own page, and recall then serve the new rule with what it replaced.
- [ ] 4.3 Same runner and arms: a note about a registered subject has `topics` holding the registered key.
- [ ] 4.4 Same runner and arms: an event at a named place lands the place in the event's row.
- [ ] 4.5 After the release, the owner of the read-only recall measurement that found the Evidence gap reruns it with its own method on saves made after the release (continuity discovery).
- [ ] 4.6 Run the strict gate before and after archive.
