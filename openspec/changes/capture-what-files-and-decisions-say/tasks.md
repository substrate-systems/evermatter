## 1. Spec and text

- [ ] 1.1 Check whether `save_source` writes the domain key into the page's `topics` today (`vocabulary_topics.page_domain_origins` reads it), and make it do so if not.
- [ ] 1.2 Reword the supersession reference in `src/evermatter/_scaffold/_Schema/references/supersession.md`: a replaced decision, rule or plan is superseded, a refuted claim keeps its verdict.
- [ ] 1.3 Add the file-row step and the named-venue event step to `src/evermatter/_scaffold/_Schema/workflow-skills/evermatter-capture/SKILL.md` and `src/evermatter/_scaffold/_Schema/SKILL.md`.
- [ ] 1.4 Name standing choices, not conclusions, in the capture check text of `src/evermatter/_hooks/evermatter_capture_nudge.py`, within its byte ceiling.
- [ ] 1.5 Regenerate the skill copies with `scripts/refresh-skill-contract.py` and `scripts/cloud-plugin.py`, and pass the generated-file checks.
- [ ] 1.6 Add the user note under `user-notes/`.

## 2. Code

- [ ] 2.1 Add `title` to `save_evidence` for a one-file call in `src/evermatter/public_tools.py` and `src/evermatter/commands.py`. Fall back to the first sentence of `description`, cut at a word boundary within the title limit, then to `Evidence: <file name>`. Several files keep their names.
- [ ] 2.2 Treat a title from `title` or `description` as set by capture: in `media_processing._SIDECAR_BOILERPLATE_RE`'s re-render, replace only the `Evidence:` and `Source:` headings that capture did not set.
- [ ] 2.3 Add `domain` to `create_note` and `save_evidence`, resolved as `save_source` resolves it, and write the key into the page's `topics`. Leave the shared resolver unchanged.
- [ ] 2.4 Refuse a `DOMAIN_NEAR_MISS` key at the entry of `create_note`, `save_evidence` and `save_source` (`src/evermatter/add.py`, `src/evermatter/vocabulary_resolution.py`), naming the registered key to send.
- [ ] 2.5 Make the capture skill and `possible_supersedes` lead the agent to `edit_note` `supersede_observation` on the earlier unit's page, to a note link to the replacing unit with no second copy, and to naming the candidate to the person when the page is not writable or the replacement is unsure. Add no argument and no relation to `links`.
- [ ] 2.6 Return `possible_supersedes` (up to three in-force `standing` units on pages sharing a domain, project or topic, ranked by retrieval) from saves whose category carries `standing`. Return none for a save with no domain, project or topic.
- [ ] 2.7 Return `record_candidates` (up to three collections sharing the save's domain or project, ranked by match to the description, with the add-it-now line) from `save_evidence`. Return none for a save with no domain or project, and keep no list of kinds in code.

## 3. Tests

- [ ] 3.1 In `tests/test_evidence_custody_default.py`, prove the title order for one file (`title`, first sentence of `description`, file name) and that several files keep their names.
- [ ] 3.2 Prove that extraction keeps a title that `title` or `description` set.
- [ ] 3.3 In `tests/test_source_taxonomy.py`, prove that all three tools put the domain key in `topics`, register a new key as today, and refuse a `DOMAIN_NEAR_MISS` key naming the registered key.
- [ ] 3.4 Prove that a note that a standing save produces links to the replacing unit and holds no second copy of the rule.
- [ ] 3.5 Prove that `possible_supersedes` appears only for the `standing` trait and holds at most three in-force units on a shared domain, project or topic, and that `record_candidates` appears only for a collection sharing the domain or project.

## 4. Real-model proof and installed checks

- [ ] 4.1 Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch, each with a tool-argument oracle; admit each new case at three draws. Meal photo with a caption, in a vault with a meals collection in the same domain: the Evidence page title says what it shows, and a row lands in that collection.
- [ ] 4.2 Same runner and arms: a newer decision on a subject with an older one in force on another page of the same domain has the agent supersede the older unit on its own page, and recall then serve the new rule with what it replaced.
- [ ] 4.3 Same runner and arms: a note about a registered subject has `topics` holding the registered key, and a near-miss key is refused and corrected in the same turn.
- [ ] 4.4 Same runner and arms: an event at a named place lands the place in the event's row.
- [ ] 4.5 After the release, the owner of the read-only recall measurement that found the Evidence gap reruns it with its own method on saves made after the release (continuity discovery).
- [ ] 4.6 Run the strict gate before and after archive.
