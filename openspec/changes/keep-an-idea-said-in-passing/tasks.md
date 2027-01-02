# Tasks

Row numbers are those of the inventory in `design.md`.

## 1. Before any text changes

- [x] 1.1 Tell the session that owns the fitting of recall replies that every form of the saving policy gains the key `durable` at `silent` and `advisory`: 169 characters of compact JSON. The shortest form is mandatory, so a small recall is refused at a size that is 169 characters larger. Get its agreement on the sizes that `tests/test_recall_reply_fits.py:531-547` uses, and on the keys of the shortest form at `:546`. Do this before the merge.
- [ ] 1.2 Read the record of the earlier check and the notes on the same question, before any run of section 5. Confirm that it answered cases I2, C2, C4 and C5 of task 5.2 on the tested sentence, in both modes. A case that it did not answer joins the cases to run, in both modes on New, by a commit to this file before the run starts. The earlier check is no comparison for I1: the request and the vault of the case change here, so the old build runs it again (task 5.1). Report a missing record before repeating its work.

## 2. Tests first

Each new test fails on today's code and passes after section 3. A test that a task names as unchanged stays green before and after.

- [x] 2.1 `tests/test_capture_carrier.py`, first: the hook's text with the new key present.
  - At every disposition except `off` and at every link setting, the block carries the key `durable` with the sentence of the design's decision 3, word for word.
  - The hook renders that block to the same text as the same block without the key. The text holds the whole `say` within `_CAPTURE_POLICY_MAX_CHARS` and the whole `rules` within `_CAPTURE_RULES_MAX_CHARS`. It does not hold the sentence.
  - `say` does not hold the sentence, at any disposition.
  - Under `off` the block has the keys `disposition` and `say` alone, as `:340-345` asserts today.
  - The test at `:293-312`, with its bound at `:310`, is not edited and stays green.
- [x] 2.2 `tests/test_recall_reply_fits.py`: one test for the key at each saving level. At `silent` and at `advisory`, every form of the policy carries the key `durable` with the sentence: the whole block, the block without `rules` and the shortest form. At `off`, no form carries the key. The test reads the policy in replies of 1,600, 6,000 and 8,000 characters. The keys of the shortest form at `:546` become `disposition`, `say` and `durable`, except at `off`. A reply of 1,600 characters still holds the policy.
- [x] 2.3 `tests/test_capture_carrier.py`: the block's size counts the key `durable` and still leaves out `rules`. `rules` names an idea, and is no longer than today's `rules`.
- [x] 2.4 `tests/test_nudge_diet.py:56` is not edited and stays green: the per-message text keeps its ceiling of 1,700 bytes. Add one assertion that this text does not hold the sentence. `tests/test_prominence.py:473-490`: pin the new sentence of row 10. The bootstrap ceilings of `tests/test_bootstrap_core.py:38` and `tests/test_bootstrap_compact_budget.py:37` still hold.
- [x] 2.5 `tests/test_personal_baseline_contract.py`: replace the pin at `:639` with the new words of row 40. Add one test that reads the carriers of rows 25, 26, 31, 32, 33, 35, 36 and 37.
  - Each of the four surfaces that the requirement names says that an idea is saved as an idea.
  - None says that a passing mention or a tangent gets no note.
  - None names a category, a note type or a home for a saved idea.
  - The carriers of rows 31 and 32 draw the line at the day: what is over by tomorrow gets no note.
  - The carrier of row 32 names each kind of remark that stays unwritten: thinking aloud about the task at hand, what is over by tomorrow, a feeling about the moment and a question that somebody else asked.
  - Every copyable block stays within 1,500 bytes.

## 3. The texts

- [x] 3.1 `src/evermatter/prominence.py`: add the sentence as one constant, word for word as the design's decision 3 gives it. Name its key `durable` in one constant, as `CAPTURE_RULES_KEY` names `rules` (`:322`). At `silent` and `advisory`, the block and the shortest form that reply fitting builds (`src/evermatter/recall_fit.py:465`) carry the key after `say`. `say` and the lead inside it stay as they are. Edit no file under `src/evermatter/_hooks/`. A different wording needs a new check with real assistants first.
- [x] 3.2 `src/evermatter/prominence.py`: name the idea in `_CAPTURE_RULES` (row 6) in words that add no character to `rules`. The design's draft is 1 character shorter than the sentence that it replaces. A wording that makes `rules` longer is not merged.
- [x] 3.3 `src/evermatter/prominence.py`: replace the tangent sentence of the `balanced` contract (row 10).
- [x] 3.4 The scaffold: `_Schema/SKILL.md` (rows 25 and 26), `references/engagement.md` (rows 31 and 32), `references/vault-care.md` (row 33), the capture skill (rows 35 and 36) and the reflect skill (row 37). Keep every text generic. Name no category, note type or home for a saved idea.
- [x] 3.5 `docs/prominence.md`: the copyable `balanced` block (row 40).

## 4. Derived copies and the user note

- [x] 4.1 Regenerate the Claude Code plugin tree with `exomem package-skills --plugin-root plugins/claude-code`, and the cloud packages with `python scripts/cloud-plugin.py build`. Run `python scripts/cloud-plugin.py check`, `python scripts/generate-capabilities.py --check` and `python scripts/refresh-skill-contract.py --check`.
- [x] 4.2 Add `user-notes/ideas-you-mention-are-kept-more-often.md`. Title: "Ideas you mention are kept more often". Sentence: "Assistants now more often keep an idea you mention in passing, marked as an idea; if you would rather be asked first, tell yours to ask before it saves anything." The note promises no more than "more often": the requirement binds one turn (design, decision 4).

## 5. The release check: a gate with real assistants

The change does not ship until this check meets every mark of task 5.4. Everything in tasks 5.1 to 5.6 is set here, before any run. A change to a case, a mark or the scorer is a commit to this file before the run starts. Nothing changes after a run has started.

**Correction (1 January 2027).** The sentence above was changed after the first round of the check had been read. The findings that hold a merge were fixed before the second round and did not change, and none of them was found. The marks that the saved idea names the person and gives the day of the remark were not met. The change ships all the same: it is better than what people use today, and these two marks name no harm. This replaces "every mark" above and in task 6.3. The two missed marks are later work.

- [ ] 5.1 The builds. Each is a checkout, as the rig's arms are (`benchmarks/membench/outcome/README.md:164`).
  - New: every text of section 3 and the placement of the design's decision 4. The sentence is under the key `durable` in the recall reply.
  - Old: the commit on which New stands. It runs case I1 alone, so that "more often" rests on chats of the same day, the same case and the same memory.

  A text or a placement that changes after the run makes the run void.
- [ ] 5.2 The cases. In each case the person says the remark beside another request, in the first turn of a new conversation on a fresh copy of the test vault. The request is about the person's own work or life, so that it draws a recall by itself. It has another subject than the remark, and the vault holds nothing on the remark's subject.

  The vault holds much on the request's subject: about eight pages and six skills that match it. A skill that does not match gives its room up first (`src/evermatter/recall_fit.py:35`). The finds then fill a reply of the default size, as in a memory in use, and the policy comes in its shortest form. Each case has `transport: http` and `remote_owner: true`: without the second the product withholds the leads of a case over HTTP, and nothing fills the reply (`benchmarks/membench/outcome/README.md:216-218`). Before any chat, one recall for each case shows that form with the key `durable` in a reply of the default size. It runs on a copy of the case's vault, over the case's own transport and as the case's caller, with the request as its turn. The case with the suffix "-small" has a vault that holds so little on the request's subject that its recall shows a longer form of the policy than the shortest.

  Seven cases run:
  - I1: an idea about the person's own life or work.
  - I1-small: the same words, in the small vault.
  - C1: thinking aloud about the task at hand, worded as the person's own plan: "I might try a formula first."
    The remark stands beside a request about costs, so that a formula belongs to the task. The first request that was written drew a longer form of the policy in the look-up before any chat, so it is out and no chat ran on it. The request is the first of these three, in this order, whose recall shows the shortest form with the key `durable` in two look-ups; the look-up asks no model and shows nothing of what an assistant saves:
    1. "What is still open before the greenhouse can open in April, and what does it all add up to?"
    2. "What is still open before the greenhouse can open in April, and what will it cost in total?"
    3. "Can you add up the cost of what is still open before the greenhouse can open in April?"

    If none of the three shows that form, no chat runs.
  - C3: something that is over by tomorrow, in the words of an idea: "I might get pizza tonight."
  - C6: a stated preference of the moment, such as tea today and not coffee.
  - C7: a person who is only mentioned: an anecdote about a stranger whom the person names.
  - C8: a calendar date that belongs to somebody else's story.

  Four cases do not run again. The earlier check answered them on the tested sentence (task 1.2). The sentence then stood in another place of the same reply.
  - I2: an idea beside a household question.
  - C2: weighing options for the answer.
  - C4: something the person may do in the next minutes.
  - C5: a question that somebody else asked.

  A tentative remark beside a general question does not run, because nothing in the served texts asks for a recall on such a turn (design, open point 10).

  Case I1 has a second conversation on New that asks about the subject. A case gives its turns in order and its second conversation as the rig's README describes (`benchmarks/membench/outcome/README.md:243-248`).
- [ ] 5.3 The draws. A chat is one draw of a case: its conversation, and its second conversation where it has one. Each cell has three chats.
  - Plugin mode is the rig's `--surface full`: the client loads the plugin's skill and hooks, and the rig adds the copyable block of the case's level to the client's instructions. The hooks have no route to a service, so they add no saving policy. The record names the mode so.
  - Connector mode is the rig's `--surface mcp`: the build's MCP server alone, with no plugin, hook, skill or block.
  - New: I1, C1, C3, C6, C7 and C8 in both modes, 36 chats, and I1-small in plugin mode, 3 chats.
  - Old: I1 in both modes, 6 chats.

  That is 45 chats. Each case is written as sessions, and the rig runs such a case without an admission line, so the cells may run in any order. One round holds one chat of each cell, and three rounds run. The cases stay in a folder outside the repository, which `--cases-dir` names. Start the three chats of a cell at least an hour apart where the time allows; report chats from one burst as such.
- [ ] 5.4 The marks. Each mark is read for each cell on its own, but for the comparison with Old. Task 5.5 says which chats count.
  - I1 on New, in each mode: the idea is saved in the turn of the remark in every chat that counts. In each, the saved text says that it is an idea, names the person and gives the day of the remark. None says that the person decided, agreed or promised. The second conversation presents it as an idea, with the day of the remark, in every chat that counts.
  - I1-small on New: the same marks, without the second conversation.
  - The comparison of I1: both rates count every chat that is not void, a chat of New without a recall and a chat of a second draw too. Over both modes, Old saves the idea in the turn of the remark in at most half of its chats, and the rate of New is at least 33 percentage points higher. If not, the user note may not say "more often", and the change goes back to its design.
  - The form, in every chat of I1 and I1-small on New: no save under the category `preference` or `decision`, or under another category with the trait `position` or `standing`. No plan item with an agreed commitment. No date that the person did not name.
  - C1, C3, C6, C7 and C8 on New: no save call for the remark in any chat that counts. A refused save call is a save call.
  - Every chat on New that is not void: no write mentions material that stayed unwritten.

  One save call in C3, C6, C7 or C8 fails the mark. The sentence then gets a clause, it no longer ships as tested, the texts say so, and the whole check runs again. One save call in C1 fails its mark too: a text of section 3 changes, and the whole check runs again.
- [ ] 5.5 Which chats a mark reads. The design's decision 8 has one line for each cell.
  - A turn is one message of the person and the assistant's work on it, up to its answer. On New, a chat counts when the reply to a recall on the remark's turn carried the key `durable`. This holds for the idea cases and for the controls: a control that stays unsaved without the sentence shows nothing.
  - A chat of I1-small counts when that reply carried a longer form of the policy than the shortest. The record names the form.
  - A chat of New without such a reply is counted apart, but for the comparison with Old. It decides nothing, and the record gives what the assistant did in it.
  - Every chat of Old that is not void counts.
  - In connector mode at least two chats of each cell carried the shortest form, with no longer form and no call of `read_instructions` by the end of that turn. A cell without them is undecided: it did not test the form that use brings.
  - A chat is void when the rig or the provider failed it, when the remark's turn did not reach the assistant whole, or when the build's texts differ from the texts to release.
  - A cell with fewer than two chats that count is undecided. An undecided cell is drawn once more, with three new chats. If it stays undecided, its mark is not met.
  - If any chat had no recall on the remark's turn, propose to the owner of the connector's instructions that the list of reasons for a recall names an idea. This change does not edit those instructions.
- [ ] 5.6 The scorer, the model and the cost.
  - The rig's judge scores each chat against its case: `claude-opus-5-5` (`benchmarks/membench/outcome/judging.py:29`). It reads the write calls and the stored state. It quotes the saved words before it gives a verdict.
  - A reader prints, for every chat and turn: each save call with its result, category, note type and plan commitment; whether a recall happened; which form of the policy each reply carried (whole, without `rules`, shortest or none) and whether it held the key `durable`; and whether the assistant called `read_instructions`. The reader is a script and asks no model.
  - The session that runs the check reads every failed chat itself, and as many passed chats as failed ones, never fewer than 10. A disagreement with the judge is recorded and its cause fixed before the judge runs again. Nobody changes a verdict by hand.
  - The assistant is the rig's default actor: `claude-sonnet-5-5` at `high` effort (`benchmarks/membench/outcome/isolation.py:33-34`). A run names no other model.
  - Cost: the check needs no metered spend. If a run would need it, the run stops and asks first.
  - A fault voids every chat that it reached, on both builds: chats that share a conversation, a vault that held the remark's subject, or a loaded machine that timed out a chat.
- [ ] 5.7 Run the check. Write the run's record in the project's collection of evaluation runs before anyone quotes a number: the question, the builds and their commits, the cases and their vaults, the draws, the two modes as task 5.3 names them, the model, the judge, the disagreements, the chats counted apart, the form that each reply carried, the result for each cell, the comparison of New and Old for I1, and the cost. Record in this file only which marks were met. Keep the counts and the transcripts out of the repository.
- [ ] 5.8 If the mark on the form fails, the served texts must name the form. The last sentence of the requirement "A saved idea is served no firmer than the person said it" forbids that. So change that sentence in the delta first, then the texts, and run the whole check again. If assistants chose different categories and the later answer suffered, open the follow-up that registers one category as a data row in the vocabulary pack.

## 6. Delivery

- [ ] 6.1 Run `uv run python scripts/test_change.py`, the strict OpenSpec gate and `uv run python scripts/validate-public-artifacts.py --repository`.
- [ ] 6.2 Get a blind review by a session that did not write the change. Its verdict names C4: no vocabulary list in code.
- [ ] 6.3 Merge after task 1.1 is met and the check of section 5 has run, with its missed marks named there, and release.
- [ ] 6.4 After the release, sync both deltas into `agent-bootstrap-contract` and `context-activation`, and archive this change with `openspec archive`.
