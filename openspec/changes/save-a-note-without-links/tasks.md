# Tasks

This change ships alone, before `save-the-note-first`. Groups 1 to 3 go into one pull request, because the warning without the new texts would invite a second note. A check that names an old test means: the test takes the new rule in the same commit, never a skip.

## 1. Inventory and cases

- [x] 1.1 List every test, text and reader that holds `RELATION_DISPOSITION_MISSING`, `RELATION_DISPOSITION_STALE`, `reviewed_none_required`, `committable_without_review`, `relation_review_hash`, `unlinked_reason` or `reviewed_none`, in `src/`, `tests/`, `docs/`, `plugins/`, `benchmarks/` and the open changes. Mark each: changes, stays, or goes. **Check:** the list is in the pull request, and `rg` finds no file that it does not name.
- [x] 1.2 Write the design's cases as a test that runs each one through `create_note`, `edit_note`, `create_file` and a queued replay. **Check:** on today's code cases 1, 3, 5 to 9, 12 and 14 fail, and the others pass. Correct the design where the result differs.

## 2. The rule

- [x] 2.1 Give the disposition finding the severity `warning`, and remove the branch that ends an accepted disposition with a refusal. **Check:** cases 1 to 12; an edit that adds another error is still refused; an edit of a page with older tolerated errors commits.
- [x] 2.2 Commit such a page with a receipt of kind `qualifying` and no decision, for a create, a replacement, an activation, a move, a status change and a recovery. `_recovery_result_reviewable` reads the warning, so that a recovery can still record a decision. **Check:** `test_semantic_creation_writers.py`, `test_semantic_lifecycle_writers.py`, `test_relation_review_preview_commit_agree.py`; a crash between receipt and page still resumes.
- [x] 2.3 Derive `relation_review_hash` from the disposition, not from `reviewed_none_required`. **Check:** a preview of an unlinked page gives the draft hash, a commit with it records the decision, and a connected page gives null.
- [x] 2.4 Drop an incomplete decision with one warning, on a create and on an edit, in the preview and in the commit. **Check:** cases 3 and 4; one test for each missing field and each route; any other decision than `reviewed_none` is refused.
- [x] 2.5 Let adoption read `relation_review_hash` to know that a review applies. Let guarded notes commit without the review fields. Let a curation plan store a step whose page stays unlinked, and name the page in its preview. **Check:** an approved adoption page still records the approver's reason; a guarded create and a restore land without review fields; a plan step with another blocking finding is still refused.
- [x] 2.6 Keep the audit useful. **Check:** `test_semantic_audit_routing.py`; an audit over one real blocker and several unlinked pages puts the blocker first and the unlinked pages in one group.
- [x] 2.7 Refuse an edit that damages or changes the id of a page that has one, on a page with a link too, and leave a call that replaces a whole file as it was. **Check:** `test_an_edit_that_damages_the_pages_own_id_is_never_saved`; `test_a_skill_file_is_replaced_as_a_whole_as_before`; `test_an_untyped_page_that_becomes_an_unlinked_note_keeps_its_id`; the comparison case `edit_note/fields_old_words` keeps its refusal.

## 3. The reply and the texts

- [x] 3.1 Return `not_linked_yet` and the optional `next_action`, and change the finding's own text and advice. **Check:** cases 1, 5, 7, 8, 9 and 12 through each writer; no text for a saved page tells the agent to send it again or names a review field; case 5 equals case 6 in the stored page and the whole reply, also for a hidden page that is created between preview and commit.
- [x] 3.2 Close a queued or kept save of such a page as done. **Check:** case 14; a kept save that an earlier release refused lands through a redeem; a resend of a failed queued save under its old key returns its failed state and reference.
- [x] 3.3 Remove the "Save unlinked?" question from the terminal app. Keep the Studio's text about what an approval records. **Check:** the terminal app saves a note without a link in one step and says that it is not linked yet.
- [x] 3.4 Change what teaches the old rule: the bootstrap contract and the tool descriptions in `commands.py` and `public_tools.py`, `agent_refusal.py`, `guarded_notes.py`, `semantic_authoring.py`, the shipped skill with its references, and the pages under `docs/`. Regenerate the skill copies under `plugins/`, the tool schemas and the capability list with their scripts. Add one file under `user-notes/`. **Check:** the list of 1.1; `tests/test_scaffold_no_leak.py`, `tests/test_agent_text_plain.py` and the schema tests; `scripts/validate-public-artifacts.py --repository`.
- [x] 3.5 Correct the open changes in the design's table "Texts that say the opposite", in the commit that changes the code. **Check:** the strict gate, and `rg` finds no open or current requirement that refuses a page for its missing link.

## 4. Proof

- [ ] 4.1 Turn the replay case `an-unlinked-page-lands-on-one-corrected-retry` into the new outcome: the note lands in the first call. Add one case: a note that fits no seeded page. The agent sees only the shipped guidance, never this change. **Check:** with `claude-sonnet-5-6` and `claude-opus-5-6`, three runs each, on a Claude subscription and without metered money: the fact is on exactly one page, no save is refused for its link, and no reply asks the person about links. In the first case the write still states the relation that the evidence gives in as many runs as the version before; when it does so in fewer, run six more on each version and hold the release if it is still two or more behind.
- [ ] 4.2 After the release, look at the first real saves on a vault in use, and keep its data out of the repository. **Check:** a dated private record: one saved note without a link, seen in `unlinked`, and no refusal with the two codes.
- [ ] 4.3 Read the result with the release before this one: a vault with the pages of cases 1, 7 and 8 and their receipts. **Check:** it reads, searches and audits every page and reports no broken receipt.

## 5. Close

- [ ] 5.1 Archive after `land-every-valid-save`, `add-guarded-note-operations` and `judge-relocations-by-what-they-change`. **Check:** the strict gate before and after the archive.
